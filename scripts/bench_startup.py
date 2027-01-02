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
import stat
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
    "budget_check_forecast_demo": ("budget", "check", "--forecast", "--demo"),
    "setup_doctor_json": ("setup", "doctor", "--json"),
    "watch_compact_once": ("watch", "--demo", "--once", "--compact"),
}
# `tokens budget check --forecast --demo` returns documented threshold exit codes
# (0=ok, 10=warn, 11=over) depending on day-of-month pacing against the demo budget,
# while real CLI/runtime failures still exit 1 or 2.
PRESET_ALLOWED_EXIT_CODES: dict[str, tuple[int, ...]] = {
    "budget_check_forecast_demo": (0, 10, 11),
}

_MIN_RUNS = 1
_MAX_RUNS = 20
_DEFAULT_RUNS = 3
_MIN_TOP_IMPORTS = 0
_MAX_TOP_IMPORTS = 50
_DEFAULT_TOP_IMPORTS = 5
_MAX_BASELINE_BYTES = 5 * 1024 * 1024
_SUBPROCESS_TIMEOUT_S = 60.0
_PROBE_SENTINEL = "__TOKENS_STARTUP_PROBE_END__"
_ASCII_UINT_RE = re.compile(r"^[0-9]+$")
_IMPORTTIME_RE = re.compile(r"^import time:\s+(\d+)\s+\|\s+(\d+)\s+\|\s+(.+?)\s*$")
_ANSI_ESC_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]"
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|[()*+][ -~]"
    r"|[@-Z\\-_]"
    r")"
    r"|\x9b[0-?]*[ -/]*[@-~]"
    r"|\x9d[^\x07\x9c\x1b]*(?:\x07|\x9c|\x1b\\)?"
    r"|[\x90\x98\x9e\x9f][^\x9c\x1b]*(?:\x9c|\x1b\\)?"
)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")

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
    allowed_rcs: tuple[int, ...] = (0,),
) -> tuple[int, int, float | None, list[dict[str, Any]]]:
    try:
        report_path.unlink()
    except FileNotFoundError:
        pass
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
    if proc.returncode not in allowed_rcs:
        return proc.returncode, 0, None, []
    if not report_path.is_file():
        return 1, 0, None, []
    lines = report_path.read_text(encoding="utf-8").splitlines()
    try:
        rc = int(lines[0].strip(), 10)
        modules_count = int(lines[1].strip(), 10)
    except (IndexError, ValueError):
        return 1, 0, None, []
    if rc != proc.returncode:
        return 1, 0, None, []
    raw_rss = lines[2] if len(lines) > 2 else ""
    peak_rss_mb = _peak_rss_mb_from_probe(raw_rss)
    top_imports = parse_importtime(proc.stderr or "", top_imports_limit)
    return rc, modules_count, peak_rss_mb, top_imports


def _normalize_zero(value: float) -> float:
    return 0.0 if value == 0.0 else value


def _sanitize_text(value: Any) -> str:
    text = str(value)
    text = _ANSI_ESC_RE.sub("", text)
    text = _CONTROL_CHARS_RE.sub("", text)
    return text.strip()


def _sanitize_md_cell(value: Any) -> str:
    text = _sanitize_text(value)
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _safe_baseline_label(path_str: str) -> str:
    cleaned = _sanitize_text(path_str)
    if not cleaned:
        return "baseline.json"
    name = cleaned.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if not name or name in (".", ".."):
        return "baseline.json"
    ascii_safe = "".join(ch if 0x20 <= ord(ch) <= 0x7E else "_" for ch in name)
    return ascii_safe or "baseline.json"


def _safe_nonneg_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        fval = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    if not math.isfinite(fval) or fval < 0.0:
        return None
    return _normalize_zero(fval)


def _safe_nonneg_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token}")


def load_baseline_file(path_str: str) -> dict[str, Any]:
    """Read and validate a prior ``bench_startup.py --json`` baseline file."""
    if not path_str or not path_str.strip() or "\x00" in path_str:
        raise ValueError("invalid --compare-baseline path")
    label = _safe_baseline_label(path_str)
    try:
        st = os.stat(path_str)
    except FileNotFoundError as exc:
        raise ValueError(f"baseline file not found: {label}") from exc
    except OSError as exc:
        raise ValueError(f"cannot access baseline file: {label}") from exc
    if stat.S_ISDIR(st.st_mode):
        raise ValueError(f"baseline path is a directory: {label}")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"baseline path is not a regular file: {label}")
    if st.st_size > _MAX_BASELINE_BYTES:
        raise ValueError(f"baseline file exceeds 5 MiB limit: {label}")
    try:
        with open(path_str, "rb") as fh:
            raw_bytes = fh.read(_MAX_BASELINE_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"cannot read baseline file: {label}") from exc
    if len(raw_bytes) > _MAX_BASELINE_BYTES:
        raise ValueError(f"baseline file exceeds 5 MiB limit: {label}")
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"baseline file is not valid UTF-8: {label}") from exc
    try:
        payload = json.loads(raw_text, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise ValueError(f"invalid baseline JSON: {label}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"baseline JSON root must be an object: {label}")
    if not isinstance(payload.get("commands"), list):
        raise ValueError(f"baseline JSON missing 'commands' list: {label}")
    return payload


def compare_against_baseline(
    current_results: list[dict[str, Any]],
    baseline_payload: dict[str, Any],
    *,
    max_delta_ms: float | None = None,
    max_delta_modules: int | None = None,
    max_delta_rss_mb: float | None = None,
) -> dict[str, Any]:
    """Compare current benchmark results against a baseline JSON payload.

    Does not mutate either input. Malformed baseline values (bool, NaN, Inf,
    negative numbers, wrong types) are safely ignored. Commands absent from
    the baseline are marked ``baseline_missing: True`` and never trigger
    regressions.
    """
    baseline_by_name: dict[str, dict[str, Any]] = {}
    raw_commands = baseline_payload.get("commands") if isinstance(baseline_payload, dict) else None
    if isinstance(raw_commands, list):
        for entry in raw_commands:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if not isinstance(name, str) or not name:
                continue
            baseline_by_name.setdefault(name, entry)

    norm_max_ms = _safe_nonneg_float(max_delta_ms) if max_delta_ms is not None else None
    norm_max_mods = _safe_nonneg_int(max_delta_modules) if max_delta_modules is not None else None
    norm_max_rss = _safe_nonneg_float(max_delta_rss_mb) if max_delta_rss_mb is not None else None

    comparisons: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []

    for item in current_results:
        name = item["name"]
        base_entry = baseline_by_name.get(name)
        if base_entry is None:
            comparisons.append({
                "command": name,
                "baseline_missing": True,
                "baseline_median_ms": None,
                "delta_ms": None,
                "baseline_modules_count": None,
                "delta_modules": None,
                "baseline_peak_rss_mb": None,
                "delta_rss_mb": None,
                "regressed": False,
            })
            continue

        cur_ms = _safe_nonneg_float(item.get("median_ms"))
        base_ms = _safe_nonneg_float(base_entry.get("median_ms"))
        delta_ms: float | None = None
        if cur_ms is not None and base_ms is not None:
            raw_d_ms = cur_ms - base_ms
            if math.isfinite(raw_d_ms):
                delta_ms = _normalize_zero(round(raw_d_ms, 3))

        cur_mods = _safe_nonneg_int(item.get("modules_count"))
        base_mods = _safe_nonneg_int(base_entry.get("modules_count"))
        delta_mods: int | None = None
        if cur_mods is not None and base_mods is not None:
            delta_mods = cur_mods - base_mods

        cur_rss = _safe_nonneg_float(item.get("peak_rss_mb"))
        base_rss = _safe_nonneg_float(base_entry.get("peak_rss_mb"))
        delta_rss: float | None = None
        if cur_rss is not None and base_rss is not None:
            raw_d_rss = cur_rss - base_rss
            if math.isfinite(raw_d_rss):
                delta_rss = _normalize_zero(round(raw_d_rss, 3))

        cmd_regressed = False
        if norm_max_ms is not None and delta_ms is not None and delta_ms > norm_max_ms:
            cmd_regressed = True
            regressions.append({
                "command": name,
                "metric": "median_ms",
                "baseline": base_ms,
                "actual": cur_ms,
                "delta": delta_ms,
                "max_delta": norm_max_ms,
            })
        if norm_max_mods is not None and delta_mods is not None and delta_mods > norm_max_mods:
            cmd_regressed = True
            regressions.append({
                "command": name,
                "metric": "modules_count",
                "baseline": base_mods,
                "actual": cur_mods,
                "delta": delta_mods,
                "max_delta": norm_max_mods,
            })
        if norm_max_rss is not None and delta_rss is not None and delta_rss > norm_max_rss:
            cmd_regressed = True
            regressions.append({
                "command": name,
                "metric": "peak_rss_mb",
                "baseline": base_rss,
                "actual": cur_rss,
                "delta": delta_rss,
                "max_delta": norm_max_rss,
            })

        comparisons.append({
            "command": name,
            "baseline_missing": False,
            "baseline_median_ms": base_ms,
            "delta_ms": delta_ms,
            "baseline_modules_count": base_mods,
            "delta_modules": delta_mods,
            "baseline_peak_rss_mb": base_rss,
            "delta_rss_mb": delta_rss,
            "regressed": cmd_regressed,
        })

    return {
        "max_delta_ms": norm_max_ms,
        "max_delta_modules": norm_max_mods,
        "max_delta_rss_mb": norm_max_rss,
        "passed": not regressions,
        "commands": comparisons,
        "regressions": regressions,
    }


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
    parser.add_argument(
        "--compare-baseline",
        type=str,
        default=None,
        action=_OnceAction,
        help="Compare current run against a prior bench_startup.py --json file (read-only)",
    )
    parser.add_argument(
        "--max-delta-ms",
        type=str,
        default=None,
        action=_OnceAction,
        help="Fail (exit 1) if median_ms exceeds baseline by more than MS (requires --compare-baseline)",
    )
    parser.add_argument(
        "--max-delta-modules",
        type=str,
        default=None,
        action=_OnceAction,
        help="Fail (exit 1) if modules_count exceeds baseline by more than N (requires --compare-baseline)",
    )
    parser.add_argument(
        "--max-delta-rss-mb",
        type=str,
        default=None,
        action=_OnceAction,
        help="Fail (exit 1) if peak_rss_mb exceeds baseline by more than MB (requires --compare-baseline)",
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
    return "n/a" if value is None else f"{_normalize_zero(value):.3f}"


def _format_delta_ms(delta: float | None, *, baseline_missing: bool = False) -> str:
    if baseline_missing:
        return "new"
    if delta is None:
        return "n/a"
    return f"{_normalize_zero(delta):+.3f}ms"


def _format_delta_modules(delta: int | None, *, baseline_missing: bool = False) -> str:
    if baseline_missing:
        return "new"
    if delta is None:
        return "n/a"
    return f"{delta:+d}"


def _format_delta_rss(delta: float | None, *, baseline_missing: bool = False) -> str:
    if baseline_missing:
        return "new"
    if delta is None:
        return "n/a"
    return f"{_normalize_zero(delta):+.3f}MB"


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
    baseline_comparison: dict[str, Any] | None = None,
    baseline_label: str | None = None,
) -> str:
    """Render a compact GitHub Step Summary Markdown table without host paths."""
    violations_by_cmd: dict[str, list[str]] = {}
    for violation in violations:
        violations_by_cmd.setdefault(violation["command"], []).append(
            _sanitize_md_cell(violation["metric"])
        )
    if baseline_comparison is None:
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

    comp_by_cmd = {
        entry["command"]: entry for entry in baseline_comparison.get("commands", [])
    }
    for reg in baseline_comparison.get("regressions", []):
        violations_by_cmd.setdefault(reg["command"], []).append(
            _sanitize_md_cell(f"delta_{reg['metric']}")
        )
    has_any_gate = has_budget or any(
        baseline_comparison.get(key) is not None
        for key in ("max_delta_ms", "max_delta_modules", "max_delta_rss_mb")
    )
    lines = [
        "| Command | Median ms | Delta ms | Min-Max ms | Modules | Delta Mods | Peak RSS MB | Delta RSS | Budget Status |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for item in results:
        name = item["name"]
        comp = comp_by_cmd.get(name, {"baseline_missing": True})
        missing = bool(comp.get("baseline_missing"))
        d_ms = _format_delta_ms(comp.get("delta_ms"), baseline_missing=missing)
        d_mods = _format_delta_modules(comp.get("delta_modules"), baseline_missing=missing)
        d_rss = _format_delta_rss(comp.get("delta_rss_mb"), baseline_missing=missing)
        status = _format_budget_status(name, violations_by_cmd, has_any_gate)
        lines.append(
            f"| `{_sanitize_md_cell(name)}` | {item['median_ms']:.3f} | {_sanitize_md_cell(d_ms)} | "
            f"{item['min_ms']:.3f}-{item['max_ms']:.3f} | "
            f"{item['modules_count']} | {_sanitize_md_cell(d_mods)} | "
            f"{_format_rss(item['peak_rss_mb'])} | {_sanitize_md_cell(d_rss)} | {status} |"
        )
    if baseline_label is not None:
        safe_label = _sanitize_md_cell(_safe_baseline_label(baseline_label))
        lines.append("")
        lines.append(f"Baseline: `{safe_label}`")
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
        max_delta_ms = _parse_budget_float(args.max_delta_ms, "--max-delta-ms")
        max_delta_modules = _parse_budget_int(args.max_delta_modules, "--max-delta-modules")
        max_delta_rss_mb = _parse_budget_float(args.max_delta_rss_mb, "--max-delta-rss-mb")
        if args.compare_baseline is None and any(
            val is not None for val in (max_delta_ms, max_delta_modules, max_delta_rss_mb)
        ):
            raise ValueError("--max-delta-* flags require --compare-baseline")
        baseline_payload: dict[str, Any] | None = None
        baseline_label: str | None = None
        if args.compare_baseline is not None:
            baseline_payload = load_baseline_file(args.compare_baseline)
            baseline_label = _safe_baseline_label(args.compare_baseline)
    except ValueError as exc:
        print(f"error: {_sanitize_text(exc)}", file=sys.stderr)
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
            allowed_rcs = PRESET_ALLOWED_EXIT_CODES.get(preset, (0,))
            samples: list[float] = []
            for _ in range(runs):
                rc, elapsed_ms = _run_timing_sample(cmd_args, env, home_dir)
                if rc not in allowed_rcs:
                    print(f"error: preset '{preset}' exited with code {rc}", file=sys.stderr)
                    return 1
                samples.append(elapsed_ms)

            probe_rc, modules_count, peak_rss_mb, top_imports = _run_probe(
                cmd_args, env, home_dir, report_path, top_imports_limit, allowed_rcs
            )
            if probe_rc not in allowed_rcs:
                print(
                    f"error: probe for preset '{preset}' exited with code {probe_rc}",
                    file=sys.stderr,
                )
                return 1

            results.append({
                "name": preset,
                "args": list(cmd_args),
                "command": "tokens " + " ".join(cmd_args),
                "exit_code": int(probe_rc),
                "runs_ms": samples,
                "min_ms": min(samples),
                "median_ms": round(float(statistics.median(samples)), 3),
                "max_ms": max(samples),
                "modules_count": modules_count,
                "peak_rss_mb": peak_rss_mb,
                "top_imports": top_imports,
            })

        violations = _evaluate_budgets(results, budget_ms, budget_modules, budget_rss_mb)
        baseline_comparison: dict[str, Any] | None = None
        if baseline_payload is not None:
            baseline_comparison = compare_against_baseline(
                results,
                baseline_payload,
                max_delta_ms=max_delta_ms,
                max_delta_modules=max_delta_modules,
                max_delta_rss_mb=max_delta_rss_mb,
            )
        regressions = baseline_comparison["regressions"] if baseline_comparison else []

        rss_values = [item["peak_rss_mb"] for item in results if item["peak_rss_mb"] is not None]
        summary = {
            "commands_count": len(results),
            "worst_median_ms": round(max(item["median_ms"] for item in results), 3),
            "max_modules_count": max(item["modules_count"] for item in results),
            "max_peak_rss_mb": round(max(rss_values), 3) if rss_values else None,
        }

        if args.json:
            payload: dict[str, Any] = {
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
            if baseline_comparison is not None:
                payload["baseline"] = {
                    "baseline_file": baseline_label,
                    **baseline_comparison,
                }
            print(json.dumps(payload, indent=2, allow_nan=False))
        elif args.markdown:
            has_budget = any(
                val is not None for val in (budget_ms, budget_modules, budget_rss_mb)
            )
            print(
                format_markdown_report(
                    results,
                    violations,
                    has_budget=has_budget,
                    baseline_comparison=baseline_comparison,
                    baseline_label=baseline_label,
                )
            )
        else:
            comp_by_cmd = (
                {entry["command"]: entry for entry in baseline_comparison["commands"]}
                if baseline_comparison is not None
                else {}
            )
            for item in results:
                line = (
                    f"{item['name']}: median={item['median_ms']:.3f}ms "
                    f"min={item['min_ms']:.3f}ms max={item['max_ms']:.3f}ms "
                    f"modules={item['modules_count']} "
                    f"peak_rss_mb={_format_rss(item['peak_rss_mb'])}"
                )
                if baseline_comparison is not None:
                    comp = comp_by_cmd.get(item["name"], {"baseline_missing": True})
                    missing = bool(comp.get("baseline_missing"))
                    line += (
                        f" delta_ms={_format_delta_ms(comp.get('delta_ms'), baseline_missing=missing)}"
                        f" delta_modules={_format_delta_modules(comp.get('delta_modules'), baseline_missing=missing)}"
                        f" delta_rss_mb={_format_delta_rss(comp.get('delta_rss_mb'), baseline_missing=missing)}"
                    )
                print(line)
                for imp in item["top_imports"]:
                    print(
                        f"  import {imp['module']}: "
                        f"cumulative={imp['cumulative_ms']:.3f}ms self={imp['self_ms']:.3f}ms"
                    )
            if baseline_label is not None:
                print(f"baseline: {baseline_label}")

        failed = False
        if violations:
            failed = True
            for violation in violations:
                print(
                    f"budget exceeded: {violation['command']} {violation['metric']}="
                    f"{violation['actual']} > {violation['budget']}",
                    file=sys.stderr,
                )
        if regressions:
            failed = True
            for reg in regressions:
                print(
                    f"baseline regression: {reg['command']} {reg['metric']} "
                    f"delta={reg['delta']} > {reg['max_delta']} "
                    f"(baseline={reg['baseline']}, actual={reg['actual']})",
                    file=sys.stderr,
                )
        return 1 if failed else 0
    except subprocess.TimeoutExpired:
        print("error: benchmark subprocess timed out", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
