#!/usr/bin/env python3
"""Zero-dependency CLI cold-start, peak RSS, and slow-import benchmark.

Runs allowlisted CLI commands as subprocesses under an isolated temporary HOME
so no real user logs, caches, or host paths are accessed or emitted.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

try:
    import resource
except ImportError:  # pragma: no cover - Windows fallback
    resource = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_COMMANDS: tuple[str, ...] = (
    "version",
    "help",
    "budget_status_demo",
    "watch_demo_once_oneline",
)
COMMAND_PRESETS: dict[str, tuple[str, ...]] = {
    "version": ("--version",),
    "help": ("--help",),
    "budget_status_demo": ("budget", "status", "--demo"),
    "watch_demo_once_oneline": ("watch", "--demo", "--once", "--oneline"),
    "compare_help": ("compare", "--help"),
    "setup_status_json": ("setup", "status", "--json"),
}

_MIN_RUNS = 1
_MAX_RUNS = 20
_DEFAULT_RUNS = 3
_MIN_TOP_IMPORTS = 0
_MAX_TOP_IMPORTS = 50
_DEFAULT_TOP_IMPORTS = 5
_SUBPROCESS_TIMEOUT_S = 60.0
_PROBE_SENTINEL = "__TOKENS_STARTUP_PROBE_END__"
_ASCII_UINT_RE = re.compile(r"^[0-9]+$")
_IMPORTTIME_RE = re.compile(r"^import time:\s+(\d+)\s+\|\s+(\d+)\s+\|\s+(.+?)\s*$")

_PROBE_SCRIPT = (
    "import sys\n"
    "report_path = sys.argv[1]\n"
    "sys.argv = ['tokens', *sys.argv[2:]]\n"
    "rc = 0\n"
    "try:\n"
    "    from tokens_cli.cli import main\n"
    "    ret = main()\n"
    "    rc = 0 if ret is None else (ret if isinstance(ret, int) else 1)\n"
    "except SystemExit as exc:\n"
    "    rc = 0 if exc.code is None else (exc.code if isinstance(exc.code, int) else 1)\n"
    "finally:\n"
    "    mod_count = len(sys.modules)\n"
    f"    sys.stderr.write('{_PROBE_SENTINEL}\\n')\n"
    "    sys.stderr.flush()\n"
    "    rss_text = ''\n"
    "    try:\n"
    "        import resource as _res\n"
    "        rss_text = str(_res.getrusage(_res.RUSAGE_SELF).ru_maxrss)\n"
    "    except Exception:\n"
    "        rss_text = ''\n"
    "    with open(report_path, 'w', encoding='utf-8') as _fh:\n"
    "        _fh.write(f'{rc}\\n{mod_count}\\n{rss_text}\\n')\n"
    "raise SystemExit(rc)\n"
)


class _OnceAction(argparse.Action):
    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace, values: Any, option_string: str | None = None) -> None:
        seen = getattr(namespace, "_seen_flags", None)
        if seen is None:
            seen = set()
            setattr(namespace, "_seen_flags", seen)
        if self.dest in seen:
            parser.error(f"duplicate option: {option_string or self.dest}")
        seen.add(self.dest)
        setattr(namespace, self.dest, values)


class _OnceStoreTrueAction(argparse.Action):
    def __init__(self, option_strings: list[str], dest: str, default: bool = False, **kwargs: Any) -> None:
        super().__init__(
            option_strings=option_strings,
            dest=dest,
            nargs=0,
            default=default,
            **kwargs,
        )

    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace, values: Any, option_string: str | None = None) -> None:
        seen = getattr(namespace, "_seen_flags", None)
        if seen is None:
            seen = set()
            setattr(namespace, "_seen_flags", seen)
        if self.dest in seen:
            parser.error(f"duplicate option: {option_string or self.dest}")
        seen.add(self.dest)
        setattr(namespace, self.dest, True)


def ru_maxrss_to_mb(value: Any, *, platform: str | None = None) -> float | None:
    """Convert platform ru_maxrss to MiB (bytes on macOS, KiB on Linux)."""
    target_platform = sys.platform if platform is None else platform
    if target_platform == "win32":
        return None
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    divisor = float(1024 * 1024) if target_platform == "darwin" else 1024.0
    return round(float(value) / divisor, 3)


def _peak_rss_mb_from_probe(raw_rss: str) -> float | None:
    if resource is None:
        return None
    text = raw_rss.strip()
    if not text:
        return None
    try:
        numeric = float(text)
    except ValueError:
        return None
    return ru_maxrss_to_mb(numeric, platform=sys.platform)


def _parse_int_range(raw: str, flag: str, minimum: int, maximum: int) -> int:
    text = raw.strip()
    if not text or not _ASCII_UINT_RE.fullmatch(text):
        raise ValueError(f"invalid {flag} value: '{raw}' (expected integer in {minimum}..{maximum})")
    value = int(text, 10)
    if value < minimum or value > maximum:
        raise ValueError(f"{flag} must be between {minimum} and {maximum}, got {value}")
    return value


def _parse_budget_float(raw: str | None, flag: str) -> float | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text or text.startswith("-"):
        raise ValueError(f"{flag} must be a finite number >= 0")
    try:
        value = float(text)
    except ValueError as exc:
        raise ValueError(f"invalid {flag} value: '{raw}'") from exc
    if not math.isfinite(value) or value < 0.0 or (
        value == 0.0 and math.copysign(1.0, value) < 0.0
    ):
        raise ValueError(f"{flag} must be a finite number >= 0")
    return value


def _parse_budget_int(raw: str | None, flag: str) -> int | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text or not _ASCII_UINT_RE.fullmatch(text):
        raise ValueError(f"{flag} must be an integer >= 0")
    return int(text, 10)


def _parse_commands_arg(raw: str | None) -> list[str]:
    if raw is None:
        return list(DEFAULT_COMMANDS)
    if not raw.strip():
        raise ValueError(
            f"invalid --commands value; choose from {', '.join(COMMAND_PRESETS)}"
        )
    parts = [item.strip().lower() for item in raw.split(",")]
    if any(not part for part in parts):
        raise ValueError(
            f"invalid --commands value; choose from {', '.join(COMMAND_PRESETS)}"
        )
    selected: list[str] = []
    seen: set[str] = set()
    for part in parts:
        if part not in COMMAND_PRESETS:
            raise ValueError(
                f"unknown command preset '{part}'; choose from {', '.join(COMMAND_PRESETS)}"
            )
        if part in seen:
            raise ValueError(f"duplicate command preset '{part}' in --commands")
        seen.add(part)
        selected.append(part)
    return selected


def parse_importtime(stderr_text: str, limit: int) -> list[dict[str, Any]]:
    """Extract top cumulative imports from Python ``-X importtime`` stderr output."""
    if limit <= 0:
        return []
    best: dict[str, tuple[int, int]] = {}
    for line in stderr_text.splitlines():
        if line.strip() == _PROBE_SENTINEL:
            break
        match = _IMPORTTIME_RE.match(line)
        if not match:
            continue
        self_us = int(match.group(1), 10)
        cumulative_us = int(match.group(2), 10)
        module = match.group(3).strip()
        if not module or "/" in module or "\\" in module or "\x00" in module:
            continue
        prev = best.get(module)
        if prev is None or (cumulative_us, self_us) > prev:
            best[module] = (cumulative_us, self_us)
    ranked = sorted(best.items(), key=lambda item: (-item[1][0], -item[1][1], item[0]))
    return [
        {
            "module": module,
            "cumulative_ms": round(cum_us / 1000.0, 3),
            "self_ms": round(self_us / 1000.0, 3),
        }
        for module, (cum_us, self_us) in ranked[:limit]
    ]


def _isolated_env(home_dir: Path, root: Path) -> dict[str, str]:
    tmp_dir = home_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env: dict[str, str] = {
        "HOME": str(home_dir),
        "USERPROFILE": str(home_dir),
        "APPDATA": str(home_dir / "appdata-roaming"),
        "LOCALAPPDATA": str(home_dir / "appdata-local"),
        "XDG_DATA_HOME": str(home_dir / "xdg-data"),
        "XDG_CONFIG_HOME": str(home_dir / "xdg-config"),
        "XDG_CACHE_HOME": str(home_dir / "xdg-cache"),
        "CLAUDE_CONFIG_DIR": str(home_dir / "claude-empty"),
        "CODEX_HOME": str(home_dir / "codex-empty"),
        "GEMINI_CLI_HOME": str(home_dir / "gemini-empty"),
        "OPENCODE_DB": str(home_dir / "opencode-empty.db"),
        "TOKENS_ANTIGRAVITY_DIR": str(home_dir / "antigravity-empty"),
        "TOKENS_CLINE_DIR": str(home_dir / "cline-empty"),
        "PI_CODING_AGENT_DIR": str(home_dir / "pi-empty"),
        "TOKENS_QWEN_DIR": str(home_dir / "qwen-empty"),
        "QWEN_HOME": str(home_dir / "qwen-home-empty"),
        "TOKENS_PROJECT_ROOTS": "",
        "TOKENS_QUOTA_DISABLE_CLI": "1",
        "PYTHONPATH": str(root / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "TZ": "UTC",
        "TMPDIR": str(tmp_dir),
        "TEMP": str(tmp_dir),
        "TMP": str(tmp_dir),
    }
    for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    return env


def _run_timing_sample(args: tuple[str, ...], env: dict[str, str], cwd: Path) -> tuple[int, float]:
    started = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-m", "tokens_cli", *args],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=_SUBPROCESS_TIMEOUT_S,
        check=False,
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return proc.returncode, round(elapsed_ms, 3)


def _run_probe(
    args: tuple[str, ...],
    env: dict[str, str],
    cwd: Path,
    report_path: Path,
    top_imports_limit: int,
) -> tuple[int, int, float | None, list[dict[str, Any]]]:
    proc = subprocess.run(
        [sys.executable, "-X", "importtime", "-c", _PROBE_SCRIPT, str(report_path), *args],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_SUBPROCESS_TIMEOUT_S,
        check=False,
    )
    if proc.returncode != 0:
        return proc.returncode, 0, None, []
    if not report_path.is_file():
        return 1, 0, None, []
    lines = report_path.read_text(encoding="utf-8").splitlines()
    try:
        rc = int(lines[0].strip(), 10)
        modules_count = int(lines[1].strip(), 10)
    except (IndexError, ValueError):
        return 1, 0, None, []
    raw_rss = lines[2] if len(lines) > 2 else ""
    peak_rss_mb = _peak_rss_mb_from_probe(raw_rss)
    top_imports = parse_importtime(proc.stderr or "", top_imports_limit)
    return rc, modules_count, peak_rss_mb, top_imports


def _evaluate_budgets(
    results: list[dict[str, Any]],
    budget_ms: float | None,
    budget_modules: int | None,
    budget_rss_mb: float | None,
) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    for item in results:
        name = item["name"]
        if budget_ms is not None and item["median_ms"] > budget_ms:
            violations.append({
                "command": name,
                "metric": "median_ms",
                "actual": item["median_ms"],
                "budget": budget_ms,
            })
        if budget_modules is not None and item["modules_count"] > budget_modules:
            violations.append({
                "command": name,
                "metric": "modules_count",
                "actual": item["modules_count"],
                "budget": budget_modules,
            })
        if (
            budget_rss_mb is not None
            and item["peak_rss_mb"] is not None
            and item["peak_rss_mb"] > budget_rss_mb
        ):
            violations.append({
                "command": name,
                "metric": "peak_rss_mb",
                "actual": item["peak_rss_mb"],
                "budget": budget_rss_mb,
            })
    return violations


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--commands",
        type=str,
        default=None,
        action=_OnceAction,
        help=(
            f"Comma-separated preset subset ({','.join(COMMAND_PRESETS)}); "
            f"default: {','.join(DEFAULT_COMMANDS)}"
        ),
    )
    parser.add_argument(
        "--runs",
        type=str,
        default=str(_DEFAULT_RUNS),
        action=_OnceAction,
        help=f"Cold-start timing runs per command ({_MIN_RUNS}..{_MAX_RUNS}); default: {_DEFAULT_RUNS}",
    )
    parser.add_argument(
        "--top-imports",
        type=str,
        default=str(_DEFAULT_TOP_IMPORTS),
        action=_OnceAction,
        help=f"Number of slowest cumulative imports to show ({_MIN_TOP_IMPORTS}..{_MAX_TOP_IMPORTS}); default: {_DEFAULT_TOP_IMPORTS}",
    )
    parser.add_argument(
        "--budget-ms",
        type=str,
        default=None,
        action=_OnceAction,
        help="Fail (exit 1) if any command median_ms exceeds MS",
    )
    parser.add_argument(
        "--budget-modules",
        type=str,
        default=None,
        action=_OnceAction,
        help="Fail (exit 1) if any command modules_count exceeds N",
    )
    parser.add_argument(
        "--budget-rss-mb",
        type=str,
        default=None,
        action=_OnceAction,
        help="Fail (exit 1) if any command peak_rss_mb exceeds MB",
    )
    output_group = parser.add_mutually_exclusive_group()
    output_group.add_argument(
        "--json",
        action=_OnceStoreTrueAction,
        help="Emit strict JSON summary without host paths or usernames",
    )
    output_group.add_argument(
        "--markdown",
        action=_OnceStoreTrueAction,
        help="Emit compact Markdown table suitable for GitHub Step Summary",
    )
    return parser


def _format_rss(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _format_budget_status(
    name: str,
    violations_by_cmd: dict[str, list[str]],
    has_budget: bool,
) -> str:
    if not has_budget:
        return "no budget"
    failed = violations_by_cmd.get(name)
    if failed:
        return f"FAIL ({', '.join(failed)})"
    return "PASS"


def format_markdown_report(
    results: list[dict[str, Any]],
    violations: list[dict[str, Any]],
    *,
    has_budget: bool,
) -> str:
    """Render a compact GitHub Step Summary Markdown table without host paths."""
    violations_by_cmd: dict[str, list[str]] = {}
    for violation in violations:
        violations_by_cmd.setdefault(violation["command"], []).append(
            str(violation["metric"])
        )
    lines = [
        "| Command | Median ms | Min-Max ms | Modules | Peak RSS MB | Budget Status |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for item in results:
        status = _format_budget_status(item["name"], violations_by_cmd, has_budget)
        lines.append(
            f"| `{item['name']}` | {item['median_ms']:.3f} | "
            f"{item['min_ms']:.3f}-{item['max_ms']:.3f} | "
            f"{item['modules_count']} | {_format_rss(item['peak_rss_mb'])} | {status} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        selected = _parse_commands_arg(args.commands)
        runs = _parse_int_range(args.runs, "--runs", _MIN_RUNS, _MAX_RUNS)
        top_imports_limit = _parse_int_range(
            args.top_imports, "--top-imports", _MIN_TOP_IMPORTS, _MAX_TOP_IMPORTS
        )
        budget_ms = _parse_budget_float(args.budget_ms, "--budget-ms")
        budget_modules = _parse_budget_int(args.budget_modules, "--budget-modules")
        budget_rss_mb = _parse_budget_float(args.budget_rss_mb, "--budget-rss-mb")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    sandbox = Path(tempfile.mkdtemp(prefix="tokens-startup-bench-"))
    try:
        home_dir = sandbox / "home"
        home_dir.mkdir(parents=True, exist_ok=True)
        report_path = sandbox / "probe-metrics.txt"
        env = _isolated_env(home_dir, ROOT)

        results: list[dict[str, Any]] = []
        for preset in selected:
            cmd_args = COMMAND_PRESETS[preset]
            samples: list[float] = []
            for _ in range(runs):
                rc, elapsed_ms = _run_timing_sample(cmd_args, env, home_dir)
                if rc != 0:
                    print(f"error: preset '{preset}' exited with code {rc}", file=sys.stderr)
                    return 1
                samples.append(elapsed_ms)

            probe_rc, modules_count, peak_rss_mb, top_imports = _run_probe(
                cmd_args, env, home_dir, report_path, top_imports_limit
            )
            if probe_rc != 0:
                print(
                    f"error: probe for preset '{preset}' exited with code {probe_rc}",
                    file=sys.stderr,
                )
                return 1

            results.append({
                "name": preset,
                "args": list(cmd_args),
                "command": "tokens " + " ".join(cmd_args),
                "exit_code": 0,
                "runs_ms": samples,
                "min_ms": min(samples),
                "median_ms": round(float(statistics.median(samples)), 3),
                "max_ms": max(samples),
                "modules_count": modules_count,
                "peak_rss_mb": peak_rss_mb,
                "top_imports": top_imports,
            })

        violations = _evaluate_budgets(results, budget_ms, budget_modules, budget_rss_mb)
        rss_values = [item["peak_rss_mb"] for item in results if item["peak_rss_mb"] is not None]
        summary = {
            "commands_count": len(results),
            "worst_median_ms": round(max(item["median_ms"] for item in results), 3),
            "max_modules_count": max(item["modules_count"] for item in results),
            "max_peak_rss_mb": round(max(rss_values), 3) if rss_values else None,
        }

        if args.json:
            payload = {
                "schema_version": 1,
                "platform": sys.platform,
                "python_version": (
                    f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
                ),
                "runs": runs,
                "top_imports_limit": top_imports_limit,
                "commands": results,
                "summary": summary,
                "budget": {
                    "budget_ms": budget_ms,
                    "budget_modules": budget_modules,
                    "budget_rss_mb": budget_rss_mb,
                    "passed": not violations,
                    "violations": violations,
                },
            }
            print(json.dumps(payload, indent=2, allow_nan=False))
        elif args.markdown:
            has_budget = any(
                val is not None for val in (budget_ms, budget_modules, budget_rss_mb)
            )
            print(format_markdown_report(results, violations, has_budget=has_budget))
        else:
            for item in results:
                print(
                    f"{item['name']}: median={item['median_ms']:.3f}ms "
                    f"min={item['min_ms']:.3f}ms max={item['max_ms']:.3f}ms "
                    f"modules={item['modules_count']} "
                    f"peak_rss_mb={_format_rss(item['peak_rss_mb'])}"
                )
                for imp in item["top_imports"]:
                    print(
                        f"  import {imp['module']}: "
                        f"cumulative={imp['cumulative_ms']:.3f}ms self={imp['self_ms']:.3f}ms"
                    )

        if violations:
            for violation in violations:
                print(
                    f"budget exceeded: {violation['command']} {violation['metric']}="
                    f"{violation['actual']} > {violation['budget']}",
                    file=sys.stderr,
                )
            return 1
        return 0
    except subprocess.TimeoutExpired:
        print("error: benchmark subprocess timed out", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
