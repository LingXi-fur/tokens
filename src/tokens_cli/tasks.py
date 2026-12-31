"""Optional agent-taskboard (atb) task cost join.

Reads `atb export --json` through a subprocess only (never imports atb),
matches each native session segment to tokens records, and prices the segment
with the same official reference rates as the cost ledger.  No atb install,
no `.taskboard/`, or a failed export simply disables the block.

Privacy: the payload carries task ids, agent names, statuses, counts and
money.  Task titles are local-only and dropped when the report is anonymized.
Segment ids, session ids and paths never enter the payload.
"""
from __future__ import annotations

import json
import math
import os
import shlex
import shutil
import statistics
import subprocess
import tempfile
import threading
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from . import config, outcomes, readers, sources as source_registry

TASKS_SCHEMA = 1
ATB_TIMEOUT_SECONDS = 120
CACHE_TTL_SECONDS = 600
CACHE_SCHEMA = 1
# atb adapter names -> tokens source names (all 9 built-in sources).
# Unknown/plugin adapters stay unmatched instead of being guessed.
ADAPTER_SOURCES = {
    "claude-code": "claude",
    "codex": "codex",
    "gemini-cli": "gemini",
    "opencode": "opencode",
    "antigravity": "antigravity",
    "cline": "cline",
    "roo": "cline",
    "roo-code": "cline",
    "kilo": "cline",
    "kilo-code": "cline",
    "pi": "pi",
    "pi-coding-agent": "pi",
    "qwen": "qwen",
    "qwen-code": "qwen",
    "ccr": "ccr",
    "claude-code-router": "ccr",
}
BASIS_KINDS = ("worktree", "command", "time_window")
COMPLETED_STATUSES = frozenset(("done", "completed", "merged", "closed"))
RUNAWAY_FLOOR_USD = Decimal("5.00")
RUNAWAY_MEDIAN_MULTIPLIER = Decimal("3")

_RUNNING = set()
_PENDING = []
_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
# Called (without arguments) after a background export finished and was
# cached, so ``tokens serve`` can rebuild its snapshot right away instead of
# showing "refreshing" until the next scheduled scan.
_LISTENERS = []
# Bumped once per completed batch of exports, and the repositories the
# last build looked at.  ``refresh_signature`` folds both into the live
# dashboard's change check, so a finished export or a changed `.taskboard/`
# forces a rebuild even when no usage log changed.
_GENERATION = 0
_LAST_REPOS = ()
_BOARD_READS = ContextVar("tokens_board_reads", default=None)


@contextmanager
def capture_board_reads():
    """Observe the exact board versions used by this build, local to its caller."""
    reads = []
    token = _BOARD_READS.set(reads)
    try:
        yield reads
    finally:
        _BOARD_READS.reset(token)


def add_refresh_listener(callback):
    with _LOCK:
        if callback not in _LISTENERS:
            _LISTENERS.append(callback)


def remove_refresh_listener(callback):
    with _LOCK:
        if callback in _LISTENERS:
            _LISTENERS.remove(callback)


def refresh_signature():
    """Hashable state that must trigger a rebuild when it changes."""
    with _LOCK:
        generation, repos = _GENERATION, _LAST_REPOS
    return generation, tuple((repo, _taskboard_signature(repo)) for repo in repos)


def _notify_listeners():
    with _LOCK:
        listeners = list(_LISTENERS)
    for callback in listeners:
        try:
            callback()
        except Exception:
            pass


def _cache_path():
    return os.path.join(config.CACHE_DIR, "atb-tasks-v1.json")


def _load_cache():
    try:
        with open(_cache_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return {"v": CACHE_SCHEMA, "repos": {}}
    if (not isinstance(data, dict) or data.get("v") != CACHE_SCHEMA
            or not isinstance(data.get("repos"), dict)):
        return {"v": CACHE_SCHEMA, "repos": {}}
    return data


def _store_entries(entries):
    """Merge changed entries only. Never race another export on a fixed temporary file."""
    with _CACHE_LOCK:
        temp = None
        try:
            data = _load_cache()
            data["repos"].update(entries)
            os.makedirs(config.CACHE_DIR, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=config.CACHE_DIR, prefix="atb-", suffix=".tmp",
                                             encoding="utf-8", delete=False) as handle:
                temp = handle.name
                json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            os.replace(temp, _cache_path())
            return True
        except (OSError, ValueError, TypeError, RecursionError):
            if temp:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
            return False


def _epoch(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def _split_command(raw, windows=None):
    """Split ``TOKENS_ATB_CMD`` into argv.

    POSIX shell rules would treat the backslashes of a Windows path such as
    ``C:\\Python\\python.exe`` as escapes and drop them, so on Windows split
    without escapes and strip one pair of surrounding quotes per argument.
    """
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return shlex.split(raw)
    parts = []
    for part in shlex.split(raw, posix=False):
        if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'":
            part = part[1:-1]
        parts.append(part)
    return parts


def _command():
    raw = os.environ.get("TOKENS_ATB_CMD", "").strip()
    if raw:
        try:
            parts = _split_command(raw)
        except ValueError:
            return None
        return parts or None
    found = shutil.which("atb")
    return [found] if found else None


def _taskboard_signature(repo):
    try:
        return os.stat(os.path.join(repo, ".taskboard")).st_mtime_ns
    except OSError:
        return None


def _candidate_repos(repos):
    candidates, seen = [], set()
    for repo in repos:
        try:
            path = os.path.realpath(repo)
        except (OSError, ValueError):
            continue
        if path in seen:
            continue
        seen.add(path)
        if _taskboard_signature(path) is not None:
            candidates.append(path)
    raw = os.environ.get("TOKENS_ATB_REPOS", "")
    for item in raw.split(os.pathsep):
        item = item.strip()
        if not item or not config._is_rooted_path(item):
            continue
        path = os.path.realpath(item)
        if path in seen:
            continue
        seen.add(path)
        if _taskboard_signature(path) is not None:
            candidates.append(path)
    return candidates


def _run_export(repo):
    """(export, error) for one repository; never raises."""
    command = _command()
    if command is None:
        return None, "atb_missing"
    try:
        completed = subprocess.run(
            [*command, "export", "--json"],
            cwd=repo, timeout=ATB_TIMEOUT_SECONDS, capture_output=True,
            text=True, encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired:
        return None, "atb_failed"
    except (OSError, ValueError):
        return None, "atb_failed"
    if completed.returncode != 0:
        return None, "atb_failed"
    try:
        export = json.loads(completed.stdout)
    except (ValueError, RecursionError):
        return None, "atb_failed"
    if not isinstance(export, dict):
        return None, "atb_failed"
    if export.get("schema") != 1:
        return None, "atb_schema"
    if not isinstance(export.get("tasks"), list):
        return None, "atb_failed"
    return export, None


def _cache_fresh(entry, signature, now_ts):
    return (isinstance(entry, dict) and entry.get("signature") == signature
            and isinstance(entry.get("fetched_at"), (int, float))
            and now_ts - entry["fetched_at"] < CACHE_TTL_SECONDS)


def _content(export):
    """Inputs to _match that can change the published task-cost block.

    Keep the full export in cache. Changes confined to e.g. stale timers,
    file activity or unrelated excluded sessions need no second log scan.
    Keep sessions intact, including their ordering, bounds and usage.
    """
    fields = ("id", "title", "agent", "status", "merged", "rework_count", "sessions")
    return (export.get("schema"), [
        tuple(task.get(field) for field in fields)
        for task in export.get("tasks", []) if isinstance(task, dict)
    ])


def _export_batch():
    """Drain pending repos serially. Publish each batch once and coalesce wakeups."""
    global _GENERATION
    changed = False
    while True:
        # Reserve all jobs through publication. New requests can still enqueue
        # other repositories while a subprocess is running, without blocking.
        with _LOCK:
            batch = list(_PENDING)
            _PENDING.clear()
        updates = {}
        dirty = False
        try:
            for repo, signature, previous in batch:
                try:
                    export, error = _run_export(repo)
                    if (previous is None or error or _taskboard_signature(repo) != signature
                            or _content(export) != _content(previous)):
                        dirty = True
                except Exception:
                    # One broken adapter must not strand the rest of the queue.
                    export, error, dirty = None, "atb_failed", True
                updates[repo] = {
                    "signature": signature, "fetched_at": time.time(),
                    "export": export, "error": error,
                }
            # A failed write must not trigger an immediate rescan/retry loop.
            if _store_entries(updates) and dirty:
                changed = True
        finally:
            with _LOCK:
                _RUNNING.difference_update(repo for repo, _, _ in batch)
                finished = not _PENDING
                if finished and changed:
                    _GENERATION += 1
        if finished:
            if changed:
                _notify_listeners()
            return


def _queue_exports(pending):
    if not pending:
        return
    with _LOCK:
        idle = not _RUNNING
        for repo, signature, previous in pending:
            if repo not in _RUNNING:
                _RUNNING.add(repo)
                _PENDING.append((repo, signature, previous))
        if idle:
            try:
                threading.Thread(target=_export_batch, name="tokens-atb-export", daemon=True).start()
            except RuntimeError:
                _PENDING.clear()
                _RUNNING.clear()


def _ensure_export(repo, background, reasons, cache, now_ts, pending, updates):
    """Return cached results while a single background worker handles stale entries."""
    entry = cache["repos"].get(repo)
    signature = _taskboard_signature(repo)
    reads = _BOARD_READS.get()
    if reads is not None:
        reads.append((repo, signature))
    if _cache_fresh(entry, signature, now_ts):
        if entry.get("error"):
            if entry["error"] in ("atb_missing", "atb_failed", "atb_schema"):
                reasons[entry["error"]] += 1
            return None, False
        return entry.get("export"), False
    if not background:
        export, error = _run_export(repo)
        updates[repo] = {
            "signature": signature, "fetched_at": now_ts,
            "export": export, "error": error,
        }
        if error:
            reasons[error] += 1
            stale = entry.get("export") if isinstance(entry, dict) else None
            return stale, False
        return export, False
    stale = entry.get("export") if isinstance(entry, dict) else None
    # With no observed board change, keep the last valid result usable while
    # revalidating. A timestamp-only renewal need not scan every log again.
    if (isinstance(stale, dict) and stale.get("schema") == 1 and isinstance(stale.get("tasks"), list)
            and signature is not None and signature == entry.get("signature") and not entry.get("error")):
        pending.append((repo, signature, stale))
        return stale, False
    pending.append((repo, signature, None))
    if stale is None:
        return None, True
    if isinstance(entry, dict) and entry.get("error") in (
            "atb_missing", "atb_failed", "atb_schema"):
        reasons[entry["error"]] += 1
    return stale, True


def _record_index(records, wanted):
    """Index only sessions with segments, keyed by source and native id."""
    index = defaultdict(list)
    if not wanted:
        return index
    for record in records:
        if not isinstance(record, dict):
            continue
        source = record.get("source")
        # Codex keeps its rollout id in ``native_session`` so the dashboard's
        # historical session shape/privacy contract is unchanged.
        session = record.get("native_session") or record.get("session")
        if not session or not isinstance(source, str):
            continue
        try:
            if (source, session) not in wanted:
                continue
        except TypeError:  # malformed, unhashable session
            continue
        total = record.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            continue
        at = _epoch(record.get("ts"))
        if at is not None:
            index[(source, session)].append((at, record))
    for rows in index.values():
        rows.sort(key=lambda item: item[0])
    return index


def _segment_bounds(segment):
    start = _epoch(segment.get("from"))
    if start is None:
        start = _epoch(segment.get("started_at"))
    end = _epoch(segment.get("to"))
    if end is None:
        end = _epoch(segment.get("last_active_at"))
    return start, end


def _price(record, rates_table):
    parts, rates = outcomes._model_rates(record, rates_table)
    if parts is None:
        return None
    return sum((Decimal(part) * rate for part, rate in zip(parts, rates)
                if rate is not None and part), Decimal(0)) / Decimal(1_000_000)


def _segments_for_session(segments):
    """Map records to at most one segment: [from, to), last segment includes to.

    ``segments`` is a list of (task, segment, from, to, final).  Records at a
    boundary go to the segment that starts there (the next one); only the last
    segment of a session may include its own ``to``.
    """
    ordered = sorted(segments, key=lambda item: (item[2] is None, item[2] or 0.0))
    starts = [item[2] if item[2] is not None else float("-inf")
              for item in ordered]
    return ordered, starts


def _assign_segment(at, ordered, starts):
    import bisect
    index = bisect.bisect_right(starts, at) - 1
    if index < 0:
        return None
    task, segment, start, end, final = ordered[index]
    if end is None:
        return None
    if at < end or (at == end and final):
        return ordered[index]
    return None


def _non_negative_int(value):
    return (value if isinstance(value, int) and not isinstance(value, bool)
            and value >= 0 else None)


def _pure_output(record):
    """Output tokens without reasoning/thoughts when billing records them.

    For OpenCode (``readers.py:opencode_parse_state``) and Gemini CLI
    (``readers.py:gemini_parse_state``), ``record["output"]`` stores
    ``output + reasoning`` (or ``output + thoughts``) to keep generation totals
    consistent, while ``billing.parts[1]`` (when certain) and
    ``billing.raw["output"]`` preserve the raw output without reasoning.
    ``atb``'s OpenCode and Gemini adapters emit raw output without reasoning
    in ``usage["output"]``; comparing ``record["output"]`` directly would flag
    any segment where reasoning exceeds 5% of ``input + output``.
    """
    parts, uncertain = readers.billing_view(record)
    if not uncertain:
        return parts[1]
    billing = record.get("billing")
    if isinstance(billing, dict):
        raw = billing.get("raw")
        if isinstance(raw, dict):
            value = _non_negative_int(raw.get("output"))
            if value is not None:
                return value
    return _non_negative_int(record.get("output")) or 0


def _comparable_usage(adapter, rows, usage):
    """Align tokens record components to the adapter's ``atb`` usage contract.

    Returns ``(comparable, expected)`` or ``(None, None)`` when ``atb`` did not
    report a positive ``total``.  Conversion rules follow both codebases:

    - ``claude-code``: ``atb`` and ``tokens`` share identical definitions for
      ``input``, ``output``, ``cache_read``, ``cache_write``, and ``total``.
    - ``opencode``: ``atb`` omits ``reasoning`` (and in event-segmented mode
      omits nested ``tokens.cache``), so ``output`` is compared against
      ``_pure_output`` (excluding ``reasoning``) and only the components ``atb``
      actually reported are summed.
    - ``gemini-cli``: ``atb`` puts raw ``tokens.output`` (excluding
      ``thoughts``) into ``usage["output"]``, but passes raw ``tokens.total``
      (which includes ``thoughts`` and ``tool``) into ``usage["total"]`` when
      present.  When ``usage["total"]`` equals the sum of reported components,
      compare with ``_pure_output``; otherwise compare raw ``record["total"]``.
    - ``codex``: ``tokens`` keeps native ``input_tokens`` (which includes
      ``cached_input_tokens``) in ``record["input"]`` and sets
      ``record["total"] = input_tokens + output_tokens``.  ``atb``'s Codex
      adapter currently passes the same native ``input_tokens`` and
      ``cached_input_tokens`` into ``finish_usage`` without ``total``, summing
      all reported components (double-counting ``cache_read`` in ``total``).
      Compare the sum of reported raw components when ``expected`` equals their
      sum, and fall back to ``record["total"]`` when ``expected`` differs (for
      example if ``atb`` reports the non-double-counted native total).
    """
    if not isinstance(usage, dict):
        return None, None
    expected = _non_negative_int(usage.get("total"))
    if not expected:
        return None, None
    reported = [part for part in ("input", "output", "cache_read", "cache_write")
                if _non_negative_int(usage.get(part)) is not None]
    reported_sum = sum(usage[part] for part in reported)

    segment_total = 0
    for record in rows:
        value = _non_negative_int(record.get("total"))
        if value is not None:
            segment_total += value
    if not reported:
        return segment_total, expected

    if adapter in ("gemini-cli", "codex") and expected != reported_sum:
        return segment_total, expected

    strip_reasoning = adapter in ("opencode", "gemini-cli")
    components = Counter()
    for record in rows:
        for part in reported:
            if part == "output" and strip_reasoning:
                components[part] += _pure_output(record)
            else:
                value = _non_negative_int(record.get(part))
                if value is not None:
                    components[part] += value
    return sum(components[part] for part in reported), expected


def _to_decimal_cost(value):
    """Parse a finite non-negative numeric cost into Decimal, else None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() and value >= 0 else None
    if isinstance(value, int):
        return Decimal(value) if value >= 0 else None
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0:
            return None
        try:
            dec = Decimal(str(value))
        except InvalidOperation:
            return None
        return dec if dec.is_finite() and dec >= 0 else None
    return None


def _decimal_median(values):
    """Exact Decimal median for a non-empty sequence of finite Decimals."""
    ordered = sorted(values)
    count = len(ordered)
    mid = count // 2
    if count % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / Decimal(2)


def _task_priced_cost(task):
    """Return exact Decimal cost for a priced task, or None if unpriced."""
    if not isinstance(task, dict):
        return None
    if "priced" in task:
        if task["priced"] is not True:
            return None
        raw = task.get("cost_usd") if "cost_usd" in task else task.get("cost")
        return _to_decimal_cost(raw)
    if "cost_usd" in task:
        return _to_decimal_cost(task.get("cost_usd"))
    return _to_decimal_cost(task.get("cost"))


def _task_completed(task):
    """Whether a task counts as completed for ROI completion rate."""
    status = task.get("status")
    normalized = status.strip().lower() if isinstance(status, str) else ""
    return normalized in COMPLETED_STATUSES or bool(task.get("merged"))


def _match_with_meta(exports, records, rates_table):
    tasks_by_id, evidence = [], Counter()
    mismatch = 0
    segment_groups = defaultdict(list)
    for repo, export in exports:
        for task in export.get("tasks", []):
            if not isinstance(task, dict):
                continue
            for segment in task.get("sessions") or []:
                if not isinstance(segment, dict):
                    continue
                source = ADAPTER_SOURCES.get(segment.get("adapter"))
                session = segment.get("id")
                start, end = _segment_bounds(segment)
                if source and session:
                    segment_groups[(source, session)].append(
                        (task, segment, start, end))
                basis = segment.get("basis")
                if basis in BASIS_KINDS:
                    evidence[basis] += 1
            tasks_by_id.append((repo, task))
    # Determine the final segment of each native session after all tasks are
    # known: its ``to`` equals the session's last activity and no other segment
    # starts at that exact time.
    finals = {}
    for key, rows in segment_groups.items():
        ends = [end for _, segment, _, end in rows
                if end is not None]
        starts_at = {start for _, _, start, _ in rows if start is not None}
        last = max(ends) if ends else None
        if last is None:
            continue
        for row in rows:
            _, segment, _, end = row
            activity = _epoch(segment.get("last_active_at"))
            final = (end == last and (activity is None or end == activity)
                     and end not in starts_at)
            if final:
                finals[(key, id(segment))] = True

    # Defer timestamp parsing and sorting until we know what can match.
    index = _record_index(records, segment_groups)
    assigned = defaultdict(list)
    for key, rows in segment_groups.items():
        prepared = [(task, segment, start, end,
                     finals.get((key, id(segment)), False))
                    for task, segment, start, end in rows]
        ordered, starts = _segments_for_session(prepared)
        for at, record in index.get(key, ()):
            hit = _assign_segment(at, ordered, starts)
            if hit is not None:
                assigned[id(hit[1])].append(record)

    known_sources = frozenset(ADAPTER_SOURCES.values())
    tasks = []
    meta = []
    for repo, task in tasks_by_id:
        cost = Decimal(0)
        tokens = matched_segments = segments_total = 0
        priced_records = 0
        cache_read_total = 0
        saw_cache_read = False
        sources = set()
        segment_rows = task.get("sessions") or []
        for segment in segment_rows:
            if not isinstance(segment, dict):
                continue
            segments_total += 1
            mapped_source = ADAPTER_SOURCES.get(segment.get("adapter"))
            if mapped_source:
                sources.add(mapped_source)
            rows = assigned.get(id(segment), ())
            if not rows:
                continue
            matched_segments += 1
            for record in rows:
                tokens += record.get("total", 0) or 0
                rec_source = record.get("source")
                if rec_source in known_sources:
                    sources.add(rec_source)
                rec_cache_read = _non_negative_int(record.get("cache_read"))
                if rec_cache_read is not None:
                    cache_read_total += rec_cache_read
                    saw_cache_read = True
                priced = _price(record, rates_table)
                if priced is not None:
                    cost += priced
                    priced_records += 1
            comparable, expected = _comparable_usage(
                segment.get("adapter"), rows, segment.get("usage"))
            if expected is not None and abs(comparable - expected) > 0.05 * max(1, expected):
                mismatch += 1
        task_id = task.get("id")
        title = task.get("title")
        agent = task.get("agent") or "unknown"
        status = task.get("status") or "unknown"
        merged = bool(task.get("merged"))
        rework_count = int(task.get("rework_count") or 0)
        tasks.append({
            "repo": repo,
            "id": task_id,
            "title": title,
            "agent": agent,
            "status": status,
            "merged": merged,
            "rework_count": rework_count,
            "cost": cost,
            "tokens": tokens,
            "segments": segments_total,
            "matched_segments": matched_segments,
        })
        meta.append({
            "id": task_id,
            "title": title,
            "agent": agent,
            "status": status,
            "merged": merged,
            "rework_count": rework_count,
            "cost": cost if priced_records > 0 else None,
            "priced": priced_records > 0,
            "tokens": tokens,
            "cache_read": cache_read_total if saw_cache_read else None,
            "source": next(iter(sources)) if len(sources) == 1 else None,
            "sources": tuple(sorted(sources)),
            "segments": segments_total,
            "matched_segments": matched_segments,
        })
    return tasks, meta, evidence, mismatch


def _match(exports, records, rates_table):
    tasks, _meta, evidence, mismatch = _match_with_meta(
        exports, records, rates_table)
    return tasks, evidence, mismatch


def _agent_rows(tasks):
    grouped = defaultdict(list)
    for task in tasks:
        grouped[task["agent"]].append(task)
    rows = []
    for agent, items in grouped.items():
        merged = [task for task in items if task["merged"]]
        costs = sorted(float(task["cost"]) for task in merged)
        avg = (sum(costs) / len(costs)) if costs else 0.0
        median = statistics.median(costs) if costs else 0.0
        reworked = sum(1 for task in items if task["rework_count"] >= 1)
        rows.append({
            "agent": agent,
            "tasks": len(items),
            "merged_tasks": len(merged),
            "avg_cost_merged": round(avg, 2),
            "median_cost_merged": round(median, 2),
            "rework_rate": round(reworked / len(items), 3) if items else 0.0,
            "avg_tokens": round(sum(task["tokens"] for task in items)
                                / len(items), 1) if items else 0.0,
            "avg_rework": round(sum(task["rework_count"] for task in items)
                                / len(items), 3) if items else 0.0,
            "unmatched_tasks": sum(1 for task in items
                                   if task["matched_segments"] == 0),
        })
    rows.sort(key=lambda row: (-row["merged_tasks"], row["agent"]))
    return rows


def summarize_agent_efficiency(task_rows):
    """Aggregate ROI efficiency metrics per agent using exact Decimal math.

    Unpriced tasks are tracked explicitly; ``total_usd`` and
    ``median_usd_per_task`` stay ``None`` when an agent has zero priced tasks
    instead of fabricating ``$0.00``.  ``cache_read_share`` is returned only
    when recorded cache-read tokens have a positive, bounded denominator.
    """
    if not task_rows:
        return []
    grouped = defaultdict(list)
    for task in task_rows:
        if not isinstance(task, dict):
            continue
        agent = task.get("agent")
        if not isinstance(agent, str) or not agent:
            agent = "unknown"
        grouped[agent].append(task)
    ranked = []
    for agent, items in grouped.items():
        total_tasks = len(items)
        completed_tasks = sum(1 for task in items if _task_completed(task))
        priced_costs = []
        total_tokens = 0
        cache_read_sum = 0
        cache_denom = 0
        saw_cache_read = False
        agent_sources = set()
        for task in items:
            raw_sources = task.get("sources")
            if isinstance(raw_sources, (list, tuple, set, frozenset)):
                for src in raw_sources:
                    if isinstance(src, str) and src:
                        agent_sources.add(src)
            else:
                src = task.get("source")
                if isinstance(src, str) and src:
                    agent_sources.add(src)
            cost_dec = _task_priced_cost(task)
            if cost_dec is not None:
                priced_costs.append(cost_dec)
            task_tokens = _non_negative_int(task.get("tokens")) or 0
            total_tokens += task_tokens
            task_cr = _non_negative_int(task.get("cache_read"))
            if task_cr is not None:
                saw_cache_read = True
                cache_read_sum += task_cr
                cache_denom += task_tokens
        priced_tasks = len(priced_costs)
        unpriced_tasks = total_tasks - priced_tasks
        total_dec = sum(priced_costs, Decimal(0)) if priced_tasks else None
        median_dec = _decimal_median(priced_costs) if priced_tasks else None
        cache_share = None
        if (saw_cache_read and cache_denom > 0
                and 0 <= cache_read_sum <= cache_denom):
            share_val = cache_read_sum / cache_denom
            if math.isfinite(share_val) and 0.0 <= share_val <= 1.0:
                cache_share = round(share_val, 4)
        row = {
            "agent": agent,
            "source": next(iter(agent_sources)) if len(agent_sources) == 1 else None,
            "total_tasks": total_tasks,
            "completed_tasks": completed_tasks,
            "completion_rate": round(completed_tasks / total_tasks, 4),
            "priced_tasks": priced_tasks,
            "unpriced_tasks": unpriced_tasks,
            "total_usd": outcomes._money(total_dec) if total_dec is not None else None,
            "median_usd_per_task": (
                outcomes._money(median_dec) if median_dec is not None else None
            ),
            "avg_tokens_per_task": round(total_tokens / total_tasks, 1),
            "cache_read_share": cache_share,
        }
        ranked.append((total_dec, row))
    ranked.sort(key=lambda item: (
        item[0] is None,
        -(item[0] if item[0] is not None else Decimal(0)),
        -item[1]["total_tasks"],
        item[1]["agent"],
    ))
    return [row for _, row in ranked]


def detect_runaway_tasks(task_rows, *, anonymize=False):
    """Flag priced tasks exceeding ``max($5.00, 3 * median_priced_task_usd)``.

    Returns privacy-safe entries sorted by cost descending.  When
    ``anonymize=True``, task titles are strictly omitted.  Paths and session
    ids never enter the output.
    """
    if not task_rows:
        return []
    priced = []
    for task in task_rows:
        cost_dec = _task_priced_cost(task)
        if cost_dec is None:
            continue
        priced.append((task, cost_dec))
    if not priced:
        return []
    median_usd = _decimal_median([cost_dec for _, cost_dec in priced])
    threshold_usd = max(
        RUNAWAY_FLOOR_USD,
        median_usd * RUNAWAY_MEDIAN_MULTIPLIER,
    )
    flagged = []
    for task, cost_dec in priced:
        if cost_dec <= threshold_usd:
            continue
        multiple = None
        if median_usd > 0:
            ratio = float(cost_dec / median_usd)
            if math.isfinite(ratio):
                multiple = round(ratio, 2)
        task_id = task.get("task_id") if "task_id" in task else task.get("id")
        agent = task.get("agent")
        status = task.get("status")
        entry = {
            "task_id": task_id,
            "agent": agent if isinstance(agent, str) and agent else "unknown",
            "status": status if isinstance(status, str) and status else "unknown",
            "cost_usd": outcomes._money(cost_dec),
            "multiple_of_median": multiple,
        }
        if not anonymize:
            title = task.get("title")
            if isinstance(title, str):
                entry["title"] = title
        flagged.append((cost_dec, entry))
    flagged.sort(key=lambda item: (-item[0], str(item[1]["task_id"] or "")))
    return [entry for _, entry in flagged]


def build_tasks(*, records, repos, rates_table, now, anonymize=False,
                background=False, include_analytics=False):
    """(tasks block or None, reasons Counter) for the outcomes build.

    ``include_analytics=False`` preserves the exact key set enforced by
    ``live_snapshot._tasks_shape``.  Passing ``include_analytics=True``
    appends incremental ``agent_leaderboard`` and ``runaway_tasks`` fields.
    """
    reasons = Counter()
    global _LAST_REPOS
    candidates = _candidate_repos(repos)
    with _LOCK:
        _LAST_REPOS = tuple(candidates)
    if not candidates:
        return None, reasons
    cache = _load_cache()
    now_ts = now.timestamp()
    exports = []
    pending, updates = [], {}
    loading = False
    for repo in candidates:
        export, running = _ensure_export(repo, background, reasons, cache,
                                         now_ts, pending, updates)
        loading = loading or running
        if export is not None:
            exports.append((repo, export))
    _queue_exports(pending)
    if updates:
        _store_entries(updates)
    if not exports:
        if loading:
            block = {
                "schema": TASKS_SCHEMA, "available": False, "loading": True,
                "generated_at": now.isoformat(), "timezone": config.timezone_name(),
                "repos": len(candidates), "evidence": {kind: 0 for kind in BASIS_KINDS},
                "agents": [], "tasks": [], "top_tasks": [],
                "reasons": dict(reasons),
            }
            if include_analytics:
                block["agent_leaderboard"] = []
                block["runaway_tasks"] = []
            return block, reasons
        return None, reasons

    matched, task_meta, evidence, mismatch = _match_with_meta(
        exports, records, rates_table)
    if mismatch:
        reasons["atb_usage_mismatch"] += mismatch
    tasks = sorted(matched, key=lambda task: (-float(task["cost"]), task["id"] or ""))
    for task in tasks:
        task["cost"] = outcomes._money(task["cost"])
        task.pop("repo", None)
        if anonymize:
            task.pop("title", None)
    agents = _agent_rows(tasks)
    top = [dict(task) for task in tasks[:5]]
    block = {
        "schema": TASKS_SCHEMA,
        "available": True,
        "loading": loading,
        "generated_at": now.isoformat(),
        "timezone": config.timezone_name(),
        "repos": len(candidates),
        "evidence": {kind: evidence.get(kind, 0) for kind in BASIS_KINDS},
        "agents": agents,
        "tasks": tasks,
        "top_tasks": top,
        "reasons": dict(reasons),
    }
    if include_analytics:
        block["agent_leaderboard"] = summarize_agent_efficiency(task_meta)
        block["runaway_tasks"] = detect_runaway_tasks(
            task_meta, anonymize=anonymize)
    return block, reasons
