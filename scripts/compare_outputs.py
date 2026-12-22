#!/usr/bin/env python3
"""Compare outcomes/dashboard/serve payloads between two source trees.

The three surfaces share one core: ``outcomes.build_outcomes`` and
``dashboard_payload.build_payload`` (the dashboard embeds the payload as its
wire; ``tokens serve`` snapshots the same payload).  A fixed clock is passed to
both trees, and both reader outputs are compared byte-for-byte first, so date
ranges, 7-day survival and the briefing are comparable.  Only values that are
*by design* derived from the current time are masked:

* ``snapshot.id`` (a digest of the payload including the generation time),
* ``quota.generated_at`` and ``quota.*.projection.projected_at``.

Everything else must be byte-identical.  Usage::

    python3 scripts/compare_outputs.py --base ../tokens-base
    python3 scripts/compare_outputs.py --base ../tokens-base --candidate .
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCES = ["antigravity", "claude", "codex", "gemini", "opencode"]
FIXED_NOW = "2026-12-09T00:00:00+00:00"

HELPER = r"""
import json, os, sys
from datetime import datetime
from tokens_cli import dashboard_payload, dashboard_wire, outcomes, readers
now = datetime.fromisoformat(os.environ["FIXED_NOW"])
records = (json.load(open(os.environ["RECORDS_PATH"], encoding="utf-8"))
           if os.environ.get("RECORDS_PATH") else readers.read_all())
block = outcomes.build_outcomes(records, now=now)
payload = dashboard_payload.build_payload(
    records,
    sources=json.loads(os.environ["SOURCES"]),
    generated_at=now,
)
wire = dashboard_wire.encode_payload(payload)
print(json.dumps({"outcomes": block, "payload": payload, "wire": wire},
                 ensure_ascii=False, default=str))
"""


def _run(tree: Path, records_path: str) -> dict:
    root = tree.resolve()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src")
    env["FIXED_NOW"] = FIXED_NOW
    env["SOURCES"] = json.dumps(SOURCES)
    env["RECORDS_PATH"] = records_path
    completed = subprocess.run(
        [sys.executable, "-c", HELPER],
        cwd=str(root), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if completed.returncode != 0:
        raise SystemExit(f"helper failed in {root}:\n{completed.stderr}")
    return json.loads(completed.stdout)


DUMP_HELPER = r"""
import json, sys
from tokens_cli import readers
json.dump(readers.read_all(), open(sys.argv[1], "w", encoding="utf-8"),
          ensure_ascii=False, separators=(",", ":"))
"""


def _dump_records(tree: Path, target: str) -> None:
    root = tree.resolve()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src")
    completed = subprocess.run(
        [sys.executable, "-c", DUMP_HELPER, target],
        cwd=str(root), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if completed.returncode != 0:
        raise SystemExit(f"record snapshot failed in {root}:\n{completed.stderr}")


def _mask_times(value, path=()):
    """Replace only the documented time-derived fields, in place."""
    if isinstance(value, dict):
        for key in list(value):
            child = path + (key,)
            if child == ("payload", "snapshot", "id"):
                value[key] = "<snapshot-id>"
            elif child[-1] in ("generated_at", "projected_at") and "quota" in path:
                value[key] = "<time>"
            else:
                _mask_times(value[key], child)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _mask_times(item, path + (str(index),))


def _diff_paths(left, right, path="", out=None, limit=20):
    if out is None:
        out = []
    if len(out) >= limit:
        return out
    if type(left) is not type(right):
        out.append(f"{path}: type {type(left).__name__} != {type(right).__name__}")
    elif isinstance(left, dict):
        for key in sorted(set(left) | set(right)):
            if key not in left or key not in right:
                out.append(f"{path}/{key}: missing on one side")
            else:
                _diff_paths(left[key], right[key], f"{path}/{key}", out, limit)
    elif isinstance(left, list):
        if len(left) != len(right):
            out.append(f"{path}: length {len(left)} != {len(right)}")
        for index, (a, b) in enumerate(zip(left, right)):
            _diff_paths(a, b, f"{path}[{index}]", out, limit)
    elif left != right:
        out.append(f"{path}: {left!r} != {right!r}")
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="baseline source tree")
    parser.add_argument("--candidate", default=".", help="candidate source tree")
    args = parser.parse_args(argv)
    # One frozen record set for both trees: the local stores can be written by
    # a running agent while the comparison executes.
    with tempfile.TemporaryDirectory() as tmp:
        records_path = os.path.join(tmp, "records.json")
        candidate_records = os.path.join(tmp, "records-candidate.json")
        _dump_records(Path(args.base), records_path)
        _dump_records(Path(args.candidate), candidate_records)
        records_ok = (Path(records_path).read_bytes()
                      == Path(candidate_records).read_bytes())
        print(f"records: {'identical' if records_ok else 'DIFFERENT'}")
        base = _run(Path(args.base), records_path)
        candidate = _run(Path(args.candidate), records_path)
    _mask_times(base)
    _mask_times(candidate)

    failed = not records_ok
    for name in ("outcomes", "payload"):
        differences = _diff_paths(base[name], candidate[name], path=name)
        status = "identical" if not differences else "DIFFERENT"
        print(f"{name}: {status}")
        for line in differences:
            print(f"  {line}")
        failed = failed or bool(differences)
    wire_ok = base["wire"] == candidate["wire"]
    print(f"dashboard/serve wire: {'identical' if wire_ok else 'DIFFERENT'}")
    failed = failed or not wire_ok
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
