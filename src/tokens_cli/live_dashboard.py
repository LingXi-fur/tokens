"""Loopback-only live Dashboard server.

The server never scans logs while answering a request. A single background
daemon thread owns the periodic scan; the HTTP handlers only read the most
recently published in-memory snapshot under a short state lock, so ``/`` and
``/api/snapshot`` stay fast even while a scan is running or blocked.
"""
import errno
import json
import logging
import os
import socket
import stat
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import (
    alerts,
    dashboard_payload,
    dashboard_wire,
    pricing_catalog,
    pricing_overrides,
    readers,
    recent_usage,
    report_dashboard,
    sources as source_registry,
)
from . import tasks as tasks_module


PRICING_REFRESH_COOLDOWN_SECONDS = 60.0
_MAX_POST_BODY_BYTES = 4096


def _reject_json_constant(token):
    raise ValueError(f"invalid_json_constant:{token}")


_SCAN_FAILED_ERROR = (
    "The local log scan failed; the last successful snapshot is still shown."
)
_SCAN_THREAD_NAME = "tokens-live-scan"
_STOP_JOIN_TIMEOUT = 5.0
_MAX_CLIENT_POLL_SECONDS = 60
#: Waiting for a client to send a request, never for server-side data.
REQUEST_TIMEOUT_SECONDS = 10.0
#: Maximum simultaneously handled connections; excess gets an empty 503.
MAX_CONCURRENT_CONNECTIONS = 32
#: Total request-line + header bytes accepted for one request.
MAX_HEADER_BYTES = 64 * 1024
TASKBOARD_POLL_SECONDS = 15
_SCAN_STAGES = ("discovery", "collection", "payload", "encoding")
_PROGRESS_PUBLISH_SECONDS = 0.25
_PROGRESS_SOURCES = frozenset(source.name for source in source_registry.SOURCES)
_LOGGER = logging.getLogger("tokens.live")
_CLIENT_DISCONNECTS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
# macOS can also surface a torn-down client socket as a plain OSError
# (EPROTOTYPE from send() during teardown, ENOTCONN/ESHUTDOWN on flush), not
# as a ConnectionError subclass; those are disconnects too, not server bugs.
_DISCONNECT_ERRNOS = frozenset(
    code for code in (errno.EPIPE, errno.ECONNRESET, errno.ECONNABORTED,
                      errno.ENOTCONN, errno.ESHUTDOWN,
                      getattr(errno, "EPROTOTYPE", None))
    if code is not None
)


def _is_client_disconnect(exc):
    return isinstance(exc, _CLIENT_DISCONNECTS) or (
        isinstance(exc, OSError) and exc.errno in _DISCONNECT_ERRNOS)


class _ScanProgress:
    """Scan-thread counters; only detached, bounded summaries get published."""
    def __init__(self, scan_id, publish):
        self.started = self.stage_started = time.monotonic()
        self.last_published = self.started
        self.publish = publish
        self.state = {
            "id": scan_id, "stage": "discovery", "outcome": "running",
            "started_at": _utc_timestamp(), "updated_at": _utc_timestamp(),
            "elapsed_seconds": 0.0,
            "stage_seconds": dict.fromkeys(_SCAN_STAGES, 0.0),
            "discovered": 0, "processed": 0, "cache_hits": 0,
            "parsed": 0, "skipped": 0,
        }
        self.flush(force=True)

    def _sample(self, now):
        state = dict(self.state)
        state["stage_seconds"] = dict(self.state["stage_seconds"])
        state["elapsed_seconds"] = max(0.0, now - self.started)
        state["stage_seconds"][state["stage"]] += max(0.0, now - self.stage_started)
        return state

    def flush(self, force=False):
        now = time.monotonic()
        if not force and now - self.last_published < _PROGRESS_PUBLISH_SECONDS:
            return
        self.last_published = now
        self.publish(self._sample(now), now)

    def transition(self, stage):
        now = time.monotonic()
        self.state["stage_seconds"][self.state["stage"]] += max(0.0, now - self.stage_started)
        self.state["stage"] = stage
        self.state["updated_at"] = _utc_timestamp()
        self.stage_started = now
        self.flush(force=True)

    def observe(self, event, source):
        if source not in _PROGRESS_SOURCES:
            return
        if event == "discovered":
            self.state["discovered"] += 1
        elif event == "skipped":
            self.state["skipped"] += 1
        elif event in ("processed_cached", "processed_parsed"):
            self.state["processed"] += 1
            self.state["cache_hits" if event == "processed_cached" else "parsed"] += 1
        else:
            return
        self.state["updated_at"] = _utc_timestamp()
        self.flush()

    def finish(self, outcome):
        # Caller commits this detached terminal sample with the snapshot state.
        self.state["outcome"] = outcome
        self.state["updated_at"] = _utc_timestamp()
        now = time.monotonic()
        return self._sample(now), now


def _utc_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _last_taskboard_signature(dashboard):
    lock = getattr(dashboard, "_lock", None)
    if lock is not None:
        with lock:
            signature = getattr(dashboard, "_signature", None)
    else:
        signature = getattr(dashboard, "_signature", None)
    if isinstance(signature, tuple) and len(signature) >= 2:
        return True, signature[1]
    return False, None


class LiveDashboard:
    def __init__(self, sources, since=None, until=None, anonymize=False, use_cache=True,
                 snapshot_store=None, on_demand=False):
        self.sources = list(sources)
        self.since = since
        self.until = until
        self.anonymize = anonymize
        self.use_cache = use_cache
        self._aliases = dashboard_payload._ReportAliases() if anonymize else None
        self._signature = None
        self._wire = None
        self._session_costs = None
        self._recent = self._recent_end = None
        self._snapshot_id = None
        self._error = None
        self._error_details = None
        self._checked_at = None
        self._has_snapshot = False
        self._refreshing = False
        self._revision = 0
        self._scan_id = 0
        self._scan = None
        self._scan_sampled_at = None
        self._restored = False
        self._storage_warning = None
        self._alerts = []
        self._snapshot_store = snapshot_store if use_cache and not anonymize else None
        # ``_lock`` only guards the atomic publish/read of the small state above.
        # ``_work_lock`` serializes the heavy scan and is taken non-blocking so a
        # new scan request is dropped instead of queueing behind a running one.
        self._lock = threading.Lock()
        self._work_lock = threading.Lock()
        self._pricing_lock = threading.Lock()
        self._overrides_lock = threading.Lock()
        self._pricing_last_refresh_at = None
        self._stop_event = threading.Event()
        # Set by stop() and by a finished background atb export (#40): the
        # scan loop wakes early so the task-cost block does not stay in its
        # "refreshing" state for a whole interval.
        self._wake_event = threading.Event()
        # In on-demand mode the export listener only marks a change. A
        # separate event lets eligible loopback reads wake the same worker.
        self.on_demand = on_demand
        self._read_event = threading.Event() if on_demand else None
        self._read_pending = False
        self._next_check = 0.0
        self._scan_thread = None
        # Render shell for the very first page before any real scan succeeded.
        # Built with explicit empty records and an explicit empty title map, so
        # it never reads raw session titles. It is never published as a snapshot.
        self._placeholder_wire = dashboard_wire.encode_payload(
            dashboard_payload.build_payload(
                [],
                since=self.since,
                until=self.until,
                sources=self.sources,
                anonymize=self.anonymize,
                aliases=self._aliases,
                session_titles={},
                # Shell before the first scan: no usage HUD, and no reason to
                # pay a quota scan or an atb export in the constructor.
                include_quota=False, atb_background=True,
            )
        )
        if self._snapshot_store is not None:
            try:
                restored = self._snapshot_store.load()
                if restored is not None:
                    wire = restored["wire"]
                    payload = dashboard_wire.decode_payload(wire)
                    self._snapshot_id = payload["snapshot"]["id"]
                    self._wire = wire
                    self._checked_at = restored["checked_at"]
                    self._has_snapshot = True
                    self._restored = True
            except Exception:
                pass  # 本机快照无效只能是 miss，不阻止首次真实扫描。

    def _publish_progress(self, state, sampled_at):
        with self._lock:
            self._scan = state
            self._scan_sampled_at = sampled_at

    def _scan_state_locked(self):
        if self._scan is None:
            return None
        state = dict(self._scan)
        state["stage_seconds"] = dict(state["stage_seconds"])
        if state["outcome"] == "running":
            elapsed = max(0.0, time.monotonic() - self._scan_sampled_at)
            state["elapsed_seconds"] += elapsed
            state["stage_seconds"][state["stage"]] += elapsed
        state["elapsed_seconds"] = round(state["elapsed_seconds"], 3)
        state["stage_seconds"] = {key: round(value, 3) for key, value in state["stage_seconds"].items()}
        return state

    # -- background lifecycle -------------------------------------------------
    def start(self, interval):
        """Start one worker. Only on-demand dashboards wait for a reader."""
        if self._scan_thread is not None and self._scan_thread.is_alive():
            return
        self._stop_event.clear()
        self._wake_event.clear()
        if self.on_demand:
            self._read_event.clear()
            self._read_pending = False
            self._next_check = 0.0
        tasks_module.add_refresh_listener(self._wake_event.set)
        self._scan_thread = threading.Thread(
            target=self._read_loop if self.on_demand else self._scan_loop,
            args=(float(interval),),
            name=_SCAN_THREAD_NAME,
            daemon=True,
        )
        self._scan_thread.start()

    def stop(self, timeout=_STOP_JOIN_TIMEOUT):
        """Wake the scan thread and stop scheduling new scans.

        A scan already blocked inside file parsing is not forcibly cancelled;
        the daemon thread is joined with a bounded timeout and will not start
        another scan once the in-flight one returns.
        """
        self._stop_event.set()
        self._wake_event.set()
        if self.on_demand:
            self._read_event.set()
        tasks_module.remove_refresh_listener(self._wake_event.set)
        thread = self._scan_thread
        if thread is not None:
            thread.join(timeout)
            # Keep the reference while the daemon is still alive so a later
            # ``start`` cannot clear the stop event and spawn a second loop.
            if not thread.is_alive():
                self._scan_thread = None

    def request_check(self):
        """Coalesce readers without doing file or adapter work in an HTTP thread."""
        if not self.on_demand:
            return
        with self._lock:
            if self._stop_event.is_set() or self._read_pending or self._refreshing:
                return
            if time.monotonic() < self._next_check and not self._wake_event.is_set():
                return
            # A change published after this point remains visible on the next read.
            self._wake_event.clear()
            self._read_pending = True
            self._read_event.set()

    def _read_loop(self, interval):
        # No timer, file stats, or board polls between reads. A completed
        # export can make the next read due early, never wake an idle Mac.
        while not self._stop_event.is_set():
            self._read_event.wait()
            self._read_event.clear()
            if self._stop_event.is_set():
                return
            try:
                self.refresh()
            finally:
                with self._lock:
                    self._next_check = time.monotonic() + interval
                    self._read_pending = False

    def _scan_loop(self, interval):
        # The atb signature that already triggered an early rescan.  If that
        # rescan failed, `_signature` keeps the old value and every poll would
        # see a "change" again, turning a 600 s retry into a full scan every
        # 15 s; one trigger per distinct signature avoids that.
        triggered_for = None
        while not self._stop_event.is_set():
            self.refresh()
            deadline = time.monotonic() + max(0.0, interval)
            while not self._stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._wake_event.clear()
                    break
                poll = TASKBOARD_POLL_SECONDS
                step = min(remaining, poll) if poll > 0 else remaining
                if self._wake_event.wait(step):
                    self._wake_event.clear()
                    break
                if self._stop_event.is_set() or time.monotonic() >= deadline:
                    self._wake_event.clear()
                    break
                # Cheaply stat `.taskboard/` during long intervals without
                # invoking `_file_signature()` over hundreds of log files (#48).
                has_sig, last_taskboard = _last_taskboard_signature(self)
                if not has_sig:
                    continue
                try:
                    current = tasks_module.refresh_signature()
                except Exception:
                    continue
                if current != last_taskboard and current != triggered_for:
                    triggered_for = current
                    self._wake_event.clear()
                    break

    # -- scanning -------------------------------------------------------------
    def _file_signature(self):
        entries = []
        for source in self.sources:
            files_fn, _ = readers.SOURCES[source]
            strict = source_registry.BY_NAME[source].strict_discovery
            try:
                paths = files_fn()
            except OSError:
                if strict:
                    raise readers.CollectionIncompleteError(source, "discovery_failed") from None
                paths = []
            for path in paths:
                wal_sig = None
                source_meta = source_registry.BY_NAME.get(source)
                if source_meta is not None and source_meta.sqlite_wal:
                    try:
                        wal_st = os.lstat(path + "-wal") if source == "ccr" else os.stat(path + "-wal")
                        wal_sig = ((wal_st.st_mtime_ns, wal_st.st_size)
                                   if source != "ccr" or stat.S_ISREG(wal_st.st_mode) else None)
                    except OSError:
                        wal_sig = None
                    if source == "ccr":
                        # Omit -shm mtime_ns: read-only SQLite WAL opens touch
                        # -shm and would cause an infinite refresh loop.
                        from . import ccr_usage
                        wal_sig = (wal_sig, ccr_usage._should_include_anthropic())
                if strict:
                    try:
                        stat_result = os.lstat(path)
                    except OSError:
                        raise readers.CollectionIncompleteError(source, "stat_failed") from None
                    # Include rejected objects too: their replacement or
                    # removal must invalidate the last successful scan.
                    entries.append((source, path, stat_result.st_mtime_ns,
                                    stat_result.st_size, stat_result.st_dev,
                                    stat_result.st_ino, stat_result.st_mode,
                                    stat_result.st_ctime_ns,
                                    readers._safe_to_parse(path, stat_result, source=source),
                                    wal_sig))
                    continue
                try:
                    stat_result = os.stat(path)
                except OSError:
                    continue
                if not readers._safe_to_parse(path, stat_result, source=source):
                    continue
                entries.append((source, path, stat_result.st_mtime_ns, stat_result.st_size, wal_sig))
        return tuple(sorted(entries))

    def refresh(self, force=False):
        """Run one scan and publish it atomically.

        Returns ``True`` when the published snapshot identity changed. Returns
        ``False`` when the work lock is already held (no queueing), when the
        file signature is unchanged, or when the scan failed.
        """
        if not self._work_lock.acquire(blocking=False):
            return False
        try:
            with self._lock:
                self._refreshing = True
                self._revision += 1
                self._scan_id += 1
                scan_id = self._scan_id
            progress = _ScanProgress(scan_id, self._publish_progress)
            stage = "discovery"
            try:
                # stat / read / build / encode all happen outside the state
                # lock, and any failure here (not just OSError) is contained so
                # the background loop can never die on a bad signature.
                # atb state rides along (#40): a finished background export
                # or a changed `.taskboard/` must rebuild the task-cost block
                # even when no usage log changed.
                signature = (self._file_signature(), tasks_module.refresh_signature())
                cutoff = recent_usage.minute(progress.state["started_at"])
                with self._lock:
                    unchanged = (not force and self._error is None
                                 and signature == self._signature and self._wire is not None)
                if unchanged:
                    terminal_scan, sampled_at = progress.finish("unchanged")
                    with self._lock:
                        self._scan = terminal_scan
                        self._scan_sampled_at = sampled_at
                        self._error = None
                        self._error_details = None
                        self._checked_at = _utc_timestamp()
                        self._recent_end = cutoff
                        self._refreshing = False
                        self._revision += 1
                    return False
                stage = "collection"
                progress.transition(stage)
                collection_report = {}
                records = readers.read_all(sources=self.sources, use_cache=self.use_cache,
                                           observer=progress.observe,
                                           collection_report=collection_report)
                # Opt-in spend alerts (#67).  A failure here must never fail the
                # scan itself; only aggregate cost fields are used.
                try:
                    recent_alerts = alerts.process_scan(
                        records, datetime.now(timezone.utc))
                except Exception:
                    recent_alerts = []
                stage = "payload"
                progress.transition(stage)
                recent = None if self.anonymize else recent_usage.RecentUsage(cutoff)
                with tasks_module.capture_board_reads() as board_reads:
                    payload = dashboard_payload.build_payload(
                        records,
                        since=self.since,
                        until=self.until,
                        sources=self.sources,
                        anonymize=self.anonymize,
                        aliases=self._aliases,
                        collection_report=collection_report,
                        recent=recent,
                        # atb export can take tens of seconds; never block the
                        # live scan thread waiting for it.
                        atb_background=True,
                    )
                if board_reads:
                    # The first scan discovers repos while building the payload.
                    # Remember the stamps actually consulted so discovery alone
                    # does not trigger another full scan at the next 15 s poll.
                    # Keep the original generation: an export finishing during
                    # the build must still invalidate this result.
                    signature = signature[0], (signature[1][0], tuple(board_reads))
                stage = "encoding"
                progress.transition(stage)
                wire = dashboard_wire.encode_payload(payload)
                snapshot_id = payload["snapshot"]["id"]
                from . import line as line_module
                session_costs = line_module.summarize_session_costs(
                    records,
                    since=self.since,
                    until=self.until,
                    anonymize=self.anonymize,
                )
            except Exception as exc:
                # Only fixed stage names and validated collection codes cross
                # the HTTP boundary; exception text may contain private data.
                details = {"stage": stage}
                if isinstance(exc, readers.CollectionIncompleteError):
                    source = getattr(exc, "source", None)
                    reason = getattr(exc, "reason", None)
                    if (isinstance(source, str) and isinstance(reason, str)
                            and source in readers.CollectionIncompleteError.SOURCES
                            and reason in readers.CollectionIncompleteError.REASONS):
                        details.update(source=source, reason=reason)
                        conflict_kind = getattr(exc, "conflict_kind", None)
                        if (stage == "collection" and source == "codex" and reason == "usage_conflict"
                                and type(conflict_kind) is str
                                and conflict_kind in readers.CollectionIncompleteError.CONFLICT_KINDS):
                            details["conflict_kind"] = conflict_kind
                            mismatch_kind = getattr(exc, "mismatch_kind", None)
                            if (conflict_kind == "legacy_anchor_mismatch"
                                    and type(mismatch_kind) is str
                                    and mismatch_kind in readers.CollectionIncompleteError.MISMATCH_KINDS):
                                details["mismatch_kind"] = mismatch_kind
                terminal_scan, sampled_at = progress.finish("failed")
                with self._lock:
                    self._scan = terminal_scan
                    self._scan_sampled_at = sampled_at
                    self._error = (_SCAN_FAILED_ERROR if self._has_snapshot else
                                   "The local log scan failed; no successful snapshot is available yet.")
                    self._error_details = details
                    self._refreshing = False
                    self._revision += 1
                return False
            terminal_scan, sampled_at = progress.finish("success")
            checked_at = _utc_timestamp()
            with self._lock:
                self._scan = terminal_scan
                self._scan_sampled_at = sampled_at
                changed = snapshot_id != self._snapshot_id
                self._signature = signature
                self._error = None
                self._error_details = None
                self._checked_at = checked_at
                self._has_snapshot = True
                self._restored = False
                self._storage_warning = None
                self._alerts = recent_alerts
                self._recent_end = cutoff
                self._recent = (None if payload.get("provenance", {}).get("skipped")
                                or payload.get("cost", {}).get("total_incomplete") else recent)
                if changed or self._wire is None:
                    self._wire = wire
                    self._snapshot_id = snapshot_id
                self._session_costs = session_costs
                published_wire = self._wire
                self._refreshing = False
                self._revision += 1
            if self._snapshot_store is not None:
                try:
                    saved = self._snapshot_store.save(published_wire, checked_at)
                except Exception:
                    saved = False
                if not saved:
                    with self._lock:
                        self._storage_warning = "write_failed"
                        self._revision += 1
            return changed
        finally:
            self._work_lock.release()

    # -- request-time reads (never scan) -------------------------------------
    def page(self, interval):
        with self._lock:
            wire = self._wire if self._wire is not None else self._placeholder_wire
            live = {
                "enabled": True,
                "interval": interval,
                "poll_interval": min(_MAX_CLIENT_POLL_SECONDS, interval),
                "has_snapshot": self._has_snapshot,
                "refreshing": self._refreshing or self._read_pending,
                "checked_at": self._checked_at,
                "error": self._error,
                "error_details": dict(self._error_details) if self._error_details else None,
                "restored": self._restored,
                "storage_warning": self._storage_warning,
                "scan": self._scan_state_locked(),
                "snapshot": self._snapshot_id,
                "revision": self._revision,
                "etag": f'"live-{self._revision}"',
            }
            if self.on_demand:
                live["on_demand"] = True
        # Rendering happens outside the state lock, on an already-captured wire.
        return report_dashboard.render_dashboard(wire, live=live)

    def response(self):
        with self._lock:
            revision = self._revision
            return {
                "wire": self._wire,
                "snapshot": self._snapshot_id,
                "error": self._error,
                "error_details": dict(self._error_details) if self._error_details else None,
                "restored": self._restored,
                "storage_warning": self._storage_warning,
                "has_snapshot": self._has_snapshot,
                "refreshing": self._refreshing or self._read_pending,
                "checked_at": self._checked_at,
                "revision": revision,
                "etag": f'"live-{revision}"',
            }

    def status(self):
        """Small, uncached telemetry; never copy or serialize the published wire."""
        with self._lock:
            return {
                "snapshot": self._snapshot_id,
                "error": self._error,
                "error_details": dict(self._error_details) if self._error_details else None,
                "has_snapshot": self._has_snapshot,
                "refreshing": self._refreshing or self._read_pending,
                "checked_at": self._checked_at,
                "revision": self._revision,
                "restored": self._restored,
                "storage_warning": self._storage_warning,
                "alerts": [dict(item) for item in self._alerts],
                "scan": self._scan_state_locked(),
            }

    def recent(self):
        """Group published counters outside the lock. Never read a file here."""
        with self._lock:
            if self.anonymize or not self._has_snapshot or self._restored or self._recent is None:
                return {"unavailable": "incomplete"}
            recent, end = self._recent, self._recent_end
            snapshot, checked_at = self._snapshot_id, self._checked_at
        return {**recent.report(end), "snapshot": snapshot, "checked_at": checked_at}

    def line(self, session_id=None):
        """Tiny today summary derived solely from the published in-memory snapshot."""
        from . import line as line_module
        with self._lock:
            wire = self._wire
            has_snapshot = self._has_snapshot
            checked_at = self._checked_at
            cached = getattr(self, "_line_cache", None)
            session_costs = getattr(self, "_session_costs", None)
        if not has_snapshot or wire is None:
            result = line_module.empty_summary()
            if session_id is not None:
                result["session_cost_usd"] = None
                result["session_cost_source"] = None
            return result
        if cached is not None and cached[0] is wire:
            result = line_module.with_checked_at(cached[1], checked_at)
        else:
            summary = line_module.summarize_wire(wire, checked_at=checked_at)
            with self._lock:
                if self._wire is wire:
                    self._line_cache = (wire, summary)
            result = dict(summary)
        result["budget"] = line_module.compute_line_budget(result)
        if session_id is not None:
            valid_sid = line_module.validate_session_id(session_id)
            entry = (
                session_costs.get(valid_sid)
                if valid_sid is not None and isinstance(session_costs, dict)
                else None
            )
            cost_usd = entry.get("cost_usd") if isinstance(entry, dict) else None
            if cost_usd is not None:
                result["session_cost_usd"] = cost_usd
                result["session_cost_source"] = "tokens"
            else:
                result["session_cost_usd"] = None
                result["session_cost_source"] = None
        return result

    def _republish_pricing_catalog(self, catalog=None):
        """Rebuild ``pricing_catalog`` inside the published wire without rescanning."""
        if catalog is None:
            catalog = pricing_catalog.load_catalog()
        matched_count = 0
        revision = 0
        filtered = None
        for _attempt in range(3):
            with self._lock:
                has_live = self._wire is not None
                wire = self._wire if has_live else self._placeholder_wire
            payload = dashboard_wire.decode_payload(wire)
            cost = payload.get("cost")
            model_names = [
                entry.get("model")
                for entry in (cost.get("models") if isinstance(cost, dict) else ()) or ()
                if isinstance(entry, dict) and isinstance(entry.get("model"), str)
            ]
            filtered = pricing_catalog.filter_catalog_for_models(
                catalog,
                model_names,
                include_overrides=not self.anonymize,
            )
            matched_count = len(filtered["prices"]) if filtered else 0
            payload["pricing_catalog"] = filtered
            new_wire = dashboard_wire.encode_payload(payload)
            with self._lock:
                current = self._wire if has_live else self._placeholder_wire
                if current is wire:
                    if has_live:
                        self._wire = new_wire
                        self._line_cache = None
                    else:
                        self._placeholder_wire = new_wire
                    self._revision += 1
                    revision = self._revision
                    break
                revision = self._revision
        return filtered, matched_count, revision

    def refresh_pricing(self, force=False, fetcher=None):
        """Explicitly fetch the public pricing catalog and update snapshot in memory.

        Never rescans local logs; only swaps ``pricing_catalog`` inside the
        published wire payload and increments ``_revision`` / ETag.
        """
        if pricing_catalog.is_offline():
            return {
                "ok": False,
                "error": "offline_disabled",
                "message": "Public pricing fetch is disabled because TOKENS_OFFLINE=1 is set.",
            }
        if not self._pricing_lock.acquire(blocking=False):
            return {
                "ok": False,
                "error": "refresh_in_progress",
                "message": "A pricing catalog refresh is already running.",
            }
        try:
            now = time.monotonic()
            if (not force and self._pricing_last_refresh_at is not None
                    and (now - self._pricing_last_refresh_at) < PRICING_REFRESH_COOLDOWN_SECONDS):
                return {
                    "ok": False,
                    "error": "cooldown",
                    "message": "Pricing catalog was refreshed recently; wait before retrying.",
                }
            res = pricing_catalog.update_catalog(source="all", fetcher=fetcher)
            if not res.get("ok"):
                return {
                    "ok": False,
                    "error": res.get("error") or "fetch_failed",
                    "errors": dict(res.get("errors") or {}),
                    "message": res.get("message") or "Could not fetch public pricing catalog.",
                }
            self._pricing_last_refresh_at = time.monotonic()
            catalog = pricing_catalog.load_catalog()
            _filtered, matched_count, revision = self._republish_pricing_catalog(catalog=catalog)
            return {
                "ok": True,
                "updated_at": res["updated_at"],
                "matched_count": matched_count,
                "total_count": res["total_count"],
                "sources": list(res["sources"]),
                "revision": revision,
            }
        finally:
            self._pricing_lock.release()

    def apply_pricing_override(self, body):
        """Mutate local ``pricing-overrides-v1.json`` and refresh snapshot in memory.

        Strictly offline: never makes network requests and never exposes local
        filesystem paths. Refused when ``self.anonymize`` is True.
        """
        if self.anonymize:
            return 403, {
                "ok": False,
                "error": "anonymized_session",
                "message": "Pricing overrides cannot be modified in an anonymized live session.",
            }
        if not isinstance(body, dict):
            return 400, {
                "ok": False,
                "error": "invalid_json",
                "message": "Request body must be a JSON object.",
            }
        action = body.get("action")
        if action not in ("set", "remove"):
            return 400, {
                "ok": False,
                "error": "invalid_action",
                "message": "Action must be 'set' or 'remove'.",
            }
        try:
            model = pricing_overrides.validate_model_id(body.get("model"))
        except ValueError:
            return 400, {
                "ok": False,
                "error": "invalid_model_id",
                "message": "Invalid model ID: must be 1..160 non-whitespace characters without control characters.",
            }

        msg_map = {
            "invalid_model_id": "Invalid model ID: must be 1..160 non-whitespace characters without control characters.",
            "invalid_free_flag": "The 'free' field must be a boolean.",
            "free_rate_conflict": "Free override cannot be combined with non-zero rates.",
            "need_input_output": "Both 'input' and 'output' rates are required unless free is true.",
            "invalid_rate": "Invalid rate: must be a finite ASCII decimal in [0, 100000] with at most 6 decimal places.",
        }

        with self._overrides_lock:
            entry = None
            removed = None
            if action == "set":
                allowed_keys = {"action", "model", "free", "input", "output", "cache_read", "cache_write"}
                if not set(body.keys()).issubset(allowed_keys):
                    return 400, {
                        "ok": False,
                        "error": "unknown_field",
                        "message": "Unexpected field in override payload.",
                    }
                free = body.get("free", False)
                if not isinstance(free, bool):
                    return 400, {
                        "ok": False,
                        "error": "invalid_free_flag",
                        "message": msg_map["invalid_free_flag"],
                    }
                try:
                    entry, _path = pricing_overrides.set_override(
                        model,
                        input_rate=body.get("input"),
                        output_rate=body.get("output"),
                        cache_read=body.get("cache_read"),
                        cache_write=body.get("cache_write"),
                        free=free,
                    )
                except ValueError as exc:
                    code = str(exc) if str(exc) in msg_map else "invalid_override"
                    return 400, {
                        "ok": False,
                        "error": code,
                        "message": msg_map.get(code, "Invalid pricing override."),
                    }
                except OSError:
                    return 500, {
                        "ok": False,
                        "error": "write_failed",
                        "message": "Could not save local pricing override.",
                    }
            else:
                if not set(body.keys()).issubset({"action", "model"}):
                    return 400, {
                        "ok": False,
                        "error": "unknown_field",
                        "message": "Unexpected field in override payload.",
                    }
                try:
                    removed, _path = pricing_overrides.remove_override(model)
                except ValueError:
                    return 400, {
                        "ok": False,
                        "error": "invalid_model_id",
                        "message": msg_map["invalid_model_id"],
                    }
                except OSError:
                    return 500, {
                        "ok": False,
                        "error": "write_failed",
                        "message": "Could not update local pricing overrides.",
                    }

            store = pricing_overrides.load_overrides()
            overrides_count = len(store.get("overrides") or {})
            filtered, matched_count, revision = self._republish_pricing_catalog()
            result = {
                "ok": True,
                "action": action,
                "model": model,
                "catalog": filtered,
                "overrides_count": overrides_count,
                "matched_count": matched_count,
                "revision": revision,
            }
            if entry is not None:
                result["free"] = entry["free"]
            if removed is not None:
                result["removed"] = removed
            return 200, result


class LiveDashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, port, dashboard, interval):
        self.dashboard = dashboard
        self.interval = interval
        self._connections = threading.BoundedSemaphore(
            max(1, MAX_CONCURRENT_CONNECTIONS))
        super().__init__(("127.0.0.1", port), LiveDashboardHandler)
        dashboard.start(interval)

    def process_request_thread(self, request, client_address):
        if not self._connections.acquire(blocking=False):
            self._send_busy(request)
            self.shutdown_request(request)
            return
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connections.release()

    @staticmethod
    def _send_busy(request):
        body = (
            "HTTP/1.1 503 Service Unavailable\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            "Content-Length: 0\r\n"
            "Cache-Control: no-store\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "Referrer-Policy: no-referrer\r\n"
            "Cross-Origin-Resource-Policy: same-origin\r\n"
            "Content-Security-Policy: frame-ancestors 'none'\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        try:
            request.settimeout(REQUEST_TIMEOUT_SECONDS)
            request.sendall(body)
            # Closing a socket with unread request bytes can reset the peer
            # before it receives the 503. Send FIN, then drain a bounded amount.
            request.shutdown(socket.SHUT_WR)
            started = time.monotonic()
            remaining = MAX_HEADER_BYTES
            while remaining > 0:
                budget = 0.1 - (time.monotonic() - started)
                if budget <= 0:
                    break
                request.settimeout(budget)
                data = request.recv(min(4096, remaining))
                if not data:
                    break
                remaining -= len(data)
        except OSError:
            pass

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if _is_client_disconnect(exc):
            _LOGGER.debug("client disconnected: %s", type(exc).__name__)
            return
        super().handle_error(request, client_address)

    def server_close(self):
        try:
            self.dashboard.stop()
        finally:
            super().server_close()


class _HeaderTooLarge(Exception):
    pass


class _HeaderBudget:
    """Socket file wrapper counting request-header bytes for one request."""

    def __init__(self, raw, limit):
        self.raw = raw
        self.limit = limit
        self.used = 0

    def reset(self):
        self.used = 0

    def readline(self, size=-1):
        if self.limit is not None:
            remaining = self.limit - self.used
            if remaining < 0:
                raise _HeaderTooLarge
            cap = remaining + 1
            size = cap if size < 0 else min(size, cap)
        line = self.raw.readline(size)
        self.used += len(line)
        if self.limit is not None and self.used > self.limit:
            raise _HeaderTooLarge
        return line

    def __getattr__(self, name):
        return getattr(self.raw, name)


class LiveDashboardHandler(BaseHTTPRequestHandler):
    server_version = "tokens-live"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)
        self._header_budget = _HeaderBudget(self.rfile, MAX_HEADER_BYTES)
        self.rfile = self._header_budget

    def handle_one_request(self):
        budget = getattr(self, "_header_budget", None)
        if budget is not None:
            budget.reset()
        try:
            super().handle_one_request()
        except _HeaderTooLarge:
            self.close_connection = True
            self._send_empty(431)

    def _send_empty(self, status):
        if not hasattr(self, "requestline"):
            self.requestline = ""
        if not hasattr(self, "request_version"):
            self.request_version = self.protocol_version
        self.close_connection = True
        try:
            self._headers(status, "text/plain; charset=utf-8")
        except OSError as exc:
            if not _is_client_disconnect(exc):
                raise
            _LOGGER.debug("client disconnected during empty response: %s", type(exc).__name__)

    def send_error(self, code, message=None, explain=None):
        headers = getattr(self, "headers", None)
        if headers is not None and not self._allowed_request():
            self._send_empty(403)
            return
        super().send_error(code, message=message, explain=explain)

    def _allowed_request(self):
        headers = getattr(self, "headers", None)
        if headers is None:
            return False
        if (headers.get("Sec-Fetch-Site") or "").strip().lower() == "cross-site":
            return False
        expected = f"127.0.0.1:{self.server.server_port}"
        if headers.get("Host") != expected:
            return False
        origin = headers.get("Origin")
        return origin is None or origin == f"http://{expected}"

    def _headers(self, status, content_type, length=0, etag=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        if etag:
            self.send_header("ETag", etag)
        self.end_headers()

    def do_GET(self):
        # A client that navigates away cancels its request; drop that quietly at
        # this boundary without masking any other error.
        try:
            self._handle_get()
        except OSError as exc:
            if not _is_client_disconnect(exc):
                raise
            _LOGGER.debug("client disconnected during request: %s", type(exc).__name__)
            return

    def do_POST(self):
        try:
            self._handle_post()
        except OSError as exc:
            if not _is_client_disconnect(exc):
                raise
            _LOGGER.debug("client disconnected during POST request: %s", type(exc).__name__)
            return

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _handle_post(self):
        if not self._allowed_request():
            self._send_empty(403)
            return
        parsed = urlsplit(self.path)
        if parsed.path == "/api/pricing/overrides":
            self._handle_post_pricing_overrides()
            return
        if parsed.path != "/api/pricing/refresh":
            self._send_empty(405)
            return
        if (self.headers.get("X-Tokens-Request") or "").strip() != "1":
            self._send_empty(403)
            return
        force = False
        raw_len = self.headers.get("Content-Length")
        if raw_len is not None:
            try:
                length = int(raw_len.strip())
            except ValueError:
                self._send_empty(400)
                return
            if length < 0 or length > _MAX_POST_BODY_BYTES:
                self._send_empty(400)
                return
            if length > 0:
                raw_body = self.rfile.read(length)
                try:
                    data = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    self._send_empty(400)
                    return
                if not isinstance(data, dict):
                    self._send_empty(400)
                    return
                force = data.get("force") is True
        result = self.server.dashboard.refresh_pricing(force=force)
        if result.get("ok"):
            status = 200
        else:
            err_code = result.get("error")
            status = {
                "cooldown": 429,
                "refresh_in_progress": 409,
                "offline_disabled": 503,
            }.get(err_code, 502)
        self._send_json(status, result)

    def _handle_post_pricing_overrides(self):
        sec_fetch = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch in ("cross-site", "same-site"):
            self._send_empty(403)
            return
        if (self.headers.get("X-Tokens-Request") or "").strip() != "1":
            self._send_empty(403)
            return
        if self.server.dashboard.anonymize:
            self.close_connection = True
            self._send_json(403, {
                "ok": False,
                "error": "anonymized_session",
                "message": "Pricing overrides cannot be modified in an anonymized live session.",
            })
            return
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self.close_connection = True
            self._send_json(400, {
                "ok": False,
                "error": "invalid_json",
                "message": "Missing Content-Length header.",
            })
            return
        try:
            length = int(raw_len.strip())
        except ValueError:
            self.close_connection = True
            self._send_json(400, {
                "ok": False,
                "error": "invalid_json",
                "message": "Invalid Content-Length header.",
            })
            return
        if length < 0:
            self.close_connection = True
            self._send_json(400, {
                "ok": False,
                "error": "invalid_json",
                "message": "Invalid Content-Length header.",
            })
            return
        if length > _MAX_POST_BODY_BYTES:
            self.close_connection = True
            self._send_json(413, {
                "ok": False,
                "error": "body_too_large",
                "message": "Request body exceeds 4096 bytes.",
            })
            return
        if length == 0:
            self._send_json(400, {
                "ok": False,
                "error": "invalid_json",
                "message": "Request body must be a JSON object.",
            })
            return
        raw_body = self.rfile.read(length)
        if len(raw_body) != length:
            self._send_json(400, {
                "ok": False,
                "error": "invalid_json",
                "message": "Incomplete request body.",
            })
            return
        try:
            data = json.loads(raw_body.decode("utf-8"), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, ValueError, RecursionError):
            self._send_json(400, {
                "ok": False,
                "error": "invalid_json",
                "message": "Request body must be valid JSON.",
            })
            return
        if not isinstance(data, dict):
            self._send_json(400, {
                "ok": False,
                "error": "invalid_json",
                "message": "Request body must be a JSON object.",
            })
            return
        status, result = self.server.dashboard.apply_pricing_override(data)
        self._send_json(status, result)

    def finish(self):
        try:
            super().finish()
        except OSError as exc:
            if not _is_client_disconnect(exc):
                raise
            _LOGGER.debug("client disconnected during flush: %s", type(exc).__name__)

    def _handle_get(self):
        if not self._allowed_request():
            self._headers(403, "text/plain; charset=utf-8")
            return
        parsed = urlsplit(self.path)
        path = parsed.path
        # Reading progress or the wire for an advertised result must not
        # immediately schedule another check. Lookback always observes that
        # result and never advances its own comparison cutoff.
        observing = path in ("/api/status", "/api/snapshot") and self.headers.get("X-Tokens-Observe") == "1"
        if (getattr(self.server.dashboard, "on_demand", False) and not observing
                and path in ("/", "/api/status", "/api/line", "/api/snapshot")):
            self.server.dashboard.request_check()
        if path == "/":
            body = self.server.dashboard.page(self.server.interval).encode("utf-8")
            self._headers(200, "text/html; charset=utf-8", len(body))
            self.wfile.write(body)
            return
        if path == "/api/status":
            body = json.dumps(self.server.dashboard.status(), ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8")
            self._headers(200, "application/json; charset=utf-8", len(body))
            self.wfile.write(body)
            return
        if path == "/api/recent":
            # No filter strings or local identifiers in URLs or access logs.
            if parsed.query:
                self._send_empty(400)
                return
            self._send_json(200, self.server.dashboard.recent())
            return
        if path == "/api/line":
            session_id = None
            if parsed.query:
                params = parse_qs(parsed.query, keep_blank_values=True)
                if "session" in params:
                    session_id = params["session"][0]
            body = json.dumps(
                self.server.dashboard.line(session_id=session_id),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            self._headers(200, "application/json; charset=utf-8", len(body))
            self.wfile.write(body)
            return
        if path == "/api/snapshot":
            response = self.server.dashboard.response()
            etag = response.get("etag") or f'"live-{response.get("revision", 0)}"'
            if self.headers.get("If-None-Match") == etag and not response.get("error"):
                self._headers(304, "application/json; charset=utf-8", etag=etag)
                return
            body = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._headers(200, "application/json; charset=utf-8", len(body), etag)
            self.wfile.write(body)
            return
        self._headers(404, "text/plain; charset=utf-8")

    def log_message(self, format_string, *args):
        return


def create_snapshot_store(sources, since=None, until=None, anonymize=False, use_cache=True):
    """serve 专属注入点；返回 None 即完全不读写私有恢复快照。"""
    if anonymize or not use_cache or sys.platform == "win32":
        return None
    from . import live_snapshot
    return live_snapshot.create_store(sources, since=since, until=until)


def create_server(port, sources, since=None, until=None, anonymize=False,
                  use_cache=True, interval=300.0, on_demand=False):
    dashboard = LiveDashboard(
        sources,
        since=since,
        until=until,
        anonymize=anonymize,
        use_cache=use_cache,
        on_demand=on_demand,
        snapshot_store=create_snapshot_store(sources, since, until,
                                             anonymize=anonymize, use_cache=use_cache),
    )
    return LiveDashboardServer(port, dashboard, interval)
