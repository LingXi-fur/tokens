from tests import _hermetic  # noqa: F401
import http.client
import errno
import io
import json
import socket
import struct
import threading
import time
import tempfile
import unittest
from unittest import mock

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tokens_cli import alerts, config, dashboard_payload, dashboard_wire, line, live_dashboard

# Generous upper bounds for synchronization waits so busy CI/host scheduling
# never causes false failures while real deadlocks or regressions still fail.
_WAIT_TIMEOUT = 15.0
_BLOCK_TIMEOUT = 30.0


class _FakeDashboard:
    """Deterministic dashboard used to exercise only the HTTP layer.

    ``start``/``stop`` are no-ops so the real background thread never runs;
    ``refresh`` exists for interface compatibility and is never invoked.
    """

    def __init__(self):
        self.calls = 0
        self.started = []
        self.stopped = 0
        self.revision = 1
        self.error = None
        self.refreshing = False

    def start(self, interval):
        self.started.append(interval)

    def stop(self, timeout=None):
        self.stopped += 1

    def refresh(self):
        self.calls += 1

    def page(self, interval):
        return "<html>live</html>"

    def response(self):
        self.calls += 1
        return {
            "wire": {"v": 1, "s": [], "d": {}},
            "snapshot": "snap-1",
            "error": self.error,
            "has_snapshot": True,
            "refreshing": self.refreshing,
            "checked_at": "2026-10-12T00:00:00+00:00",
            "revision": self.revision,
            "etag": f'"live-{self.revision}"',
        }


class ScanLoopWakeTests(unittest.TestCase):
    """A finished atb export wakes the scan loop instead of waiting an interval."""

    def test_wake_rescans_early_and_stop_exits(self):
        holder = type("Holder", (), {})()
        holder._stop_event = threading.Event()
        holder._wake_event = threading.Event()
        scans = []
        second = threading.Event()

        def refresh():
            scans.append(time.monotonic())
            if len(scans) >= 2:
                second.set()

        holder.refresh = refresh
        thread = threading.Thread(
            target=live_dashboard.LiveDashboard._scan_loop,
            args=(holder, 3600.0), daemon=True)
        thread.start()
        deadline = time.monotonic() + _WAIT_TIMEOUT
        while not scans and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(1, len(scans))
        holder._wake_event.set()
        self.assertTrue(second.wait(_WAIT_TIMEOUT), "a wake must trigger a scan before the interval")
        holder._stop_event.set()
        holder._wake_event.set()
        thread.join(_WAIT_TIMEOUT)
        self.assertFalse(thread.is_alive())

    @staticmethod
    def _make_holder(refresh_fn):
        holder = type("Holder", (), {})()
        holder._stop_event = threading.Event()
        holder._wake_event = threading.Event()
        holder._lock = threading.Lock()
        holder._signature = None
        holder.refresh = refresh_fn
        return holder

    @staticmethod
    def _stop_holder(holder, thread):
        holder._stop_event.set()
        holder._wake_event.set()
        thread.join(_WAIT_TIMEOUT)

    def test_default_taskboard_poll_interval_is_fifteen_seconds(self):
        self.assertEqual(15, live_dashboard.TASKBOARD_POLL_SECONDS)

    def test_taskboard_change_rescans_before_interval(self):
        state = {"sig": (0, (("/repo", 100),))}
        scans = []
        first = threading.Event()
        second = threading.Event()

        def refresh():
            with holder._lock:
                holder._signature = ((), state["sig"])
            scans.append(time.monotonic())
            first.set()
            if len(scans) >= 2:
                second.set()

        holder = self._make_holder(refresh)
        holder._file_signature = mock.Mock(side_effect=AssertionError("must not stat logs while waiting"))
        with mock.patch.object(live_dashboard, "TASKBOARD_POLL_SECONDS", 0.02), \
                mock.patch.object(live_dashboard.tasks_module, "refresh_signature",
                                  side_effect=lambda: state["sig"]):
            thread = threading.Thread(
                target=live_dashboard.LiveDashboard._scan_loop,
                args=(holder, 3600.0), daemon=True)
            thread.start()
            try:
                self.assertTrue(first.wait(_WAIT_TIMEOUT))
                self.assertEqual(1, len(scans))
                state["sig"] = (0, (("/repo", 200),))
                self.assertTrue(second.wait(_WAIT_TIMEOUT), "a .taskboard/ change must trigger a scan before the interval")
                holder._file_signature.assert_not_called()
            finally:
                self._stop_holder(holder, thread)
        self.assertFalse(thread.is_alive())

    def test_failed_rescan_is_not_retried_every_poll(self):
        # A rescan that fails keeps the old `_signature`; the same atb
        # signature must not trigger another early scan on every poll.
        scans = []
        first = threading.Event()
        retriggered = threading.Event()

        def refresh():
            scans.append(time.monotonic())
            if len(scans) == 1:
                with holder._lock:
                    holder._signature = ((), (0, (("/repo", 100),)))
                first.set()
            elif len(scans) >= 3:
                retriggered.set()
            # Later scans "fail": `_signature` stays at the old value.

        holder = self._make_holder(refresh)
        state = {"sig": (0, (("/repo", 100),))}
        with mock.patch.object(live_dashboard, "TASKBOARD_POLL_SECONDS", 0.02), \
                mock.patch.object(live_dashboard.tasks_module, "refresh_signature",
                                  side_effect=lambda: state["sig"]):
            thread = threading.Thread(
                target=live_dashboard.LiveDashboard._scan_loop,
                args=(holder, 3600.0), daemon=True)
            thread.start()
            try:
                self.assertTrue(first.wait(_WAIT_TIMEOUT))
                state["sig"] = (0, (("/repo", 200),))
                deadline = time.monotonic() + _WAIT_TIMEOUT
                while len(scans) < 2 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(2, len(scans), "the change triggers one early scan")
                self.assertFalse(retriggered.wait(0.5),
                                 "a failed scan must not be retried every poll")
                state["sig"] = (0, (("/repo", 300),))
                self.assertTrue(retriggered.wait(_WAIT_TIMEOUT), "a newer change triggers again")
            finally:
                self._stop_holder(holder, thread)
        self.assertFalse(thread.is_alive())

    def test_unchanged_taskboard_does_not_rescan_early(self):
        for signature in ((0, (("/repo", 100),)), (0, ())):
            with self.subTest(signature=signature):
                scans = []
                first = threading.Event()
                polled = threading.Event()
                poll_count = {"n": 0}
                started_wait = {}

                def refresh():
                    with holder._lock:
                        holder._signature = ((), signature)
                    scans.append(time.monotonic())
                    started_wait.setdefault("t", time.monotonic())
                    first.set()

                def refresh_sig():
                    poll_count["n"] += 1
                    if poll_count["n"] >= 4:
                        polled.set()
                    return signature

                holder = self._make_holder(refresh)
                with mock.patch.object(live_dashboard, "TASKBOARD_POLL_SECONDS", 0.02), \
                        mock.patch.object(live_dashboard.tasks_module, "refresh_signature",
                                          side_effect=refresh_sig):
                    thread = threading.Thread(
                        target=live_dashboard.LiveDashboard._scan_loop,
                        args=(holder, 3600.0), daemon=True)
                    thread.start()
                    try:
                        self.assertTrue(first.wait(_WAIT_TIMEOUT))
                        self.assertTrue(polled.wait(_WAIT_TIMEOUT))
                        elapsed = time.monotonic() - started_wait["t"]
                        self.assertGreaterEqual(elapsed, 0.04)
                        self.assertEqual(1, len(scans))
                    finally:
                        self._stop_holder(holder, thread)
                self.assertFalse(thread.is_alive())

    def test_no_prior_signature_does_not_rescan_early(self):
        scans = []
        first = threading.Event()
        calls = {"n": 0}

        def refresh():
            scans.append(time.monotonic())
            first.set()

        def changing_sig():
            calls["n"] += 1
            return (0, (("/repo", calls["n"]),))

        holder = self._make_holder(refresh)
        with mock.patch.object(live_dashboard, "TASKBOARD_POLL_SECONDS", 0.02), \
                mock.patch.object(live_dashboard.tasks_module, "refresh_signature",
                                  side_effect=changing_sig):
            thread = threading.Thread(
                target=live_dashboard.LiveDashboard._scan_loop,
                args=(holder, 3600.0), daemon=True)
            thread.start()
            try:
                self.assertTrue(first.wait(_WAIT_TIMEOUT))
                time.sleep(0.08)
                self.assertEqual(1, len(scans))
            finally:
                self._stop_holder(holder, thread)
        self.assertFalse(thread.is_alive())

    def test_taskboard_poll_exception_keeps_loop_alive(self):
        scans = []
        first = threading.Event()
        second = threading.Event()
        errored = threading.Event()
        calls = {"n": 0}

        def refresh():
            with holder._lock:
                holder._signature = ((), (0, (("/repo", 100),)))
            scans.append(time.monotonic())
            first.set()
            if len(scans) >= 2:
                second.set()

        def flaky_sig():
            calls["n"] += 1
            if calls["n"] <= 2:
                if calls["n"] == 2:
                    errored.set()
                raise OSError("stat failed")
            return (0, (("/repo", 200),))

        holder = self._make_holder(refresh)
        with mock.patch.object(live_dashboard, "TASKBOARD_POLL_SECONDS", 0.02), \
                mock.patch.object(live_dashboard.tasks_module, "refresh_signature",
                                  side_effect=flaky_sig):
            thread = threading.Thread(
                target=live_dashboard.LiveDashboard._scan_loop,
                args=(holder, 3600.0), daemon=True)
            thread.start()
            try:
                self.assertTrue(first.wait(_WAIT_TIMEOUT))
                self.assertTrue(errored.wait(_WAIT_TIMEOUT))
                self.assertTrue(thread.is_alive())
                self.assertTrue(second.wait(_WAIT_TIMEOUT), "loop must survive refresh_signature errors and keep polling")
            finally:
                self._stop_holder(holder, thread)
        self.assertFalse(thread.is_alive())

    def test_stop_exits_immediately_during_taskboard_wait(self):
        first = threading.Event()

        def refresh():
            with holder._lock:
                holder._signature = ((), (0, (("/repo", 100),)))
            first.set()

        holder = self._make_holder(refresh)
        with mock.patch.object(live_dashboard, "TASKBOARD_POLL_SECONDS", 60.0), \
                mock.patch.object(live_dashboard.tasks_module, "refresh_signature",
                                  return_value=(0, (("/repo", 100),))):
            thread = threading.Thread(
                target=live_dashboard.LiveDashboard._scan_loop,
                args=(holder, 3600.0), daemon=True)
            thread.start()
            self.assertTrue(first.wait(_WAIT_TIMEOUT))
            time.sleep(0.02)
            started = time.monotonic()
            self._stop_holder(holder, thread)
            elapsed = time.monotonic() - started
        self.assertFalse(thread.is_alive())
        # Normally <0.05s; 10s allows heavy host load while still proving stop
        # did not wait for the 60s TASKBOARD_POLL_SECONDS sleep.
        self.assertLess(elapsed, 10.0)


class LiveDashboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        # No test may touch a real source root, cache, router or raw title entry.
        patches = (
            mock.patch.multiple(config,
                HOME=str(root), CLAUDE_PROJECTS=str(root / "claude"),
                GEMINI_TMP=str(root / "gemini"), CODEX_SESSIONS=str(root / "codex"),
                CODEX_ARCHIVED_SESSIONS=str(root / "archive"),
                CACHE_DIR=str(root / "cache"), CACHE_FILE=str(root / "cache" / "records.json"),
                OUT_DIR=str(root / "out"), SESSION_SUMMARY_FILE=str(root / "out" / "titles.json"),
                CCR_ROUTER_FILE=str(root / "router.js")),
            mock.patch("tokens_cli.readers._ccr_signature", return_value=None),
            mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries",
                       return_value={}),
            mock.patch("tokens_cli.dashboard_payload.readers.build_session_index",
                       return_value={}),
            mock.patch("tokens_cli.dashboard_payload.readers.session_title",
                       return_value=""),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def record(date, model="model-a", session="session-a", cwd="/synthetic/project"):
        return {
            "source": "claude",
            "ts": f"{date}T08:00:00+00:00",
            "date": date,
            "model": model,
            "input": 70,
            "output": 20,
            "cache_read": 10,
            "cache_write": 0,
            "total": 100,
            "session": session,
            "cwd": cwd,
        }

    @staticmethod
    def blocking_read_all(entered, release):
        def read_all(**kwargs):
            entered.set()
            release.wait(_BLOCK_TIMEOUT)
            return []
        return read_all

    def start_server(self, dashboard=None):
        dashboard = dashboard or _FakeDashboard()
        server = live_dashboard.LiveDashboardServer(0, dashboard, 300)
        # Small poll_interval so server.shutdown() returns promptly in cleanup.
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        # addCleanup runs LIFO: shutdown must precede join, or join burns its
        # whole timeout while the server thread is still serving.
        self.addCleanup(thread.join, _WAIT_TIMEOUT)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, dashboard

    def start_real_server(self, dashboard):
        server = live_dashboard.LiveDashboardServer(0, dashboard, 300)
        # Small poll_interval so server.shutdown() returns promptly in cleanup.
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        # addCleanup runs LIFO: shutdown must precede join, or join burns its
        # whole timeout while the server thread is still serving.
        self.addCleanup(thread.join, _WAIT_TIMEOUT)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def request(self, server, path, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=_WAIT_TIMEOUT)
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response, body

    # -- opt-in read-driven collection ---------------------------------------
    def wait_idle(self, dashboard):
        deadline = time.monotonic() + _WAIT_TIMEOUT
        while dashboard.status()["refreshing"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_on_demand_empty_shell_never_restores_sessions_or_queues_exports(self):
        with mock.patch("tokens_cli.outcomes._load_outcomes_cache") as sessions, \
                mock.patch("tokens_cli.tasks.build_tasks") as tasks, \
                mock.patch("tokens_cli.live_dashboard.readers.read_all") as collect:
            for enabled in (True, False):
                dashboard = live_dashboard.LiveDashboard(["codex"], on_demand=enabled)
                with mock.patch.object(live_dashboard.report_dashboard, "render_dashboard") as render:
                    dashboard.page(300)
                    self.assertEqual(bool(render.call_args.kwargs["live"].get("on_demand")), enabled)
                payload = dashboard_wire.decode_payload(dashboard._placeholder_wire)
                self.assertEqual(payload["outcomes"]["projects"], [])
                self.assertIsNone(payload["outcomes"]["tasks"])
            sessions.assert_not_called()
            tasks.assert_not_called()
            collect.assert_not_called()

    def test_on_demand_ignores_idle_and_rejected_reads_then_coalesces_tabs(self):
        dashboard = live_dashboard.LiveDashboard(["claude"], on_demand=True)
        entered, release = threading.Event(), threading.Event()
        workers = []

        def blocked():
            workers.append(threading.current_thread())
            entered.set()
            release.wait(_BLOCK_TIMEOUT)

        with mock.patch.object(dashboard, "refresh", side_effect=blocked) as scan:
            server, _ = self.start_server(dashboard)
            try:
                # A completed export alone does not wake an idle instance.
                live_dashboard.tasks_module._notify_listeners()
                for path, headers, status in (
                        ("/favicon.ico", {}, 404), ("/api/recent?bad", {}, 400),
                        ("/api/status", {"Sec-Fetch-Site": "cross-site"}, 403),
                        ("/", {"Host": "example.invalid"}, 403)):
                    self.assertEqual(self.request(server, path, headers)[0].status, status)
                self.assertFalse(entered.wait(0.05))
                self.assertFalse(dashboard.status()["refreshing"])
                response, raw = self.request(server, "/api/status")
                self.assertEqual(response.status, 200)
                self.assertTrue(json.loads(raw)["refreshing"])
                self.assertTrue(entered.wait(_WAIT_TIMEOUT))
                self.assertIs(workers[0], dashboard._scan_thread)
                for path in ("/?meter=1", "/api/snapshot", "/api/status", "/api/recent"):
                    self.assertEqual(self.request(server, path)[0].status, 200)
                self.assertTrue(dashboard.response()["refreshing"])
                self.assertEqual(scan.call_count, 1)
            finally:
                release.set()
            self.wait_idle(dashboard)
            # Opening another tab within the interval must not start a second scan.
            self.request(server, "/")
            self.assertFalse(dashboard.status()["refreshing"])
            self.assertEqual(scan.call_count, 1)
            self.assertFalse(dashboard._read_event.is_set())

    def test_on_demand_due_requests_export_completion_and_clean_restart(self):
        dashboard = live_dashboard.LiveDashboard(["claude"], on_demand=True)
        calls = []
        with mock.patch.object(dashboard, "refresh", side_effect=lambda: calls.append(1)):
            server, _ = self.start_server(dashboard)
            for path in ("/api/status", "/api/snapshot", "/api/recent"):
                headers = {} if path == "/api/recent" else {"X-Tokens-Observe": "1"}
                self.assertEqual(self.request(server, path, headers)[0].status, 200)
            self.assertFalse(dashboard.status()["refreshing"])
            self.assertFalse(dashboard._read_event.is_set())
            self.assertEqual(calls, [])
            for number, path in enumerate(("/", "/api/snapshot", "/api/line", "/api/status"), 1):
                # Model an expired interval without changing the global clock.
                with dashboard._lock:
                    dashboard._next_check = time.monotonic() - 1
                self.assertEqual(self.request(server, path)[0].status, 200)
                self.wait_idle(dashboard)
                self.assertEqual(len(calls), number)
            live_dashboard.tasks_module._notify_listeners()
            self.assertFalse(dashboard._read_event.is_set())
            self.assertEqual(len(calls), 4)
            self.request(server, "/api/status")
            self.wait_idle(dashboard)
            self.assertEqual(len(calls), 5)
            dashboard.stop()
            self.assertIsNone(dashboard._scan_thread)
            dashboard.request_check()
            self.assertFalse(dashboard.status()["refreshing"])
            dashboard.start(300)
            self.assertFalse(dashboard._read_event.is_set())
            dashboard.request_check()
            self.wait_idle(dashboard)
            self.assertEqual(len(calls), 6)

    def test_on_demand_failure_is_rate_limited_and_last_snapshot_survives(self):
        dashboard = live_dashboard.LiveDashboard(["claude"], on_demand=True)
        with mock.patch.object(dashboard, "_file_signature", side_effect=[("a",), ("b",), ("b",)]), \
                mock.patch.object(live_dashboard.readers, "read_all",
                                  side_effect=[[self.record("2026-07-01")], OSError("private"), []]) as reads:
            server, _ = self.start_server(dashboard)
            self.request(server, "/api/status")
            self.wait_idle(dashboard)
            self.assertTrue(dashboard.status()["has_snapshot"])
            previous = dashboard.response()["wire"]
            with dashboard._lock:
                dashboard._next_check = 0
            self.request(server, "/api/status")
            self.wait_idle(dashboard)
            self.assertTrue(dashboard.status()["error"])
            self.assertIs(dashboard.response()["wire"], previous)
            for _ in range(4):
                _, raw = self.request(server, "/api/status")
                self.assertNotIn(b"private", raw)
            self.assertEqual(reads.call_count, 2)
            with dashboard._lock:
                dashboard._next_check = 0
            dashboard.request_check()
            self.wait_idle(dashboard)
            self.assertEqual(reads.call_count, 3)
            self.assertFalse(dashboard.status()["error"])

    # -- HTTP surface and security -------------------------------------------
    def test_slow_request_connection_times_out(self):
        server, _ = self.start_server()
        sock = None
        try:
            with mock.patch.object(live_dashboard, "REQUEST_TIMEOUT_SECONDS", 0.1):
                sock = socket.create_connection(
                    ("127.0.0.1", server.server_port), timeout=_WAIT_TIMEOUT)
                sock.settimeout(_WAIT_TIMEOUT)
                sock.sendall(
                    f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{server.server_port}\r\n".encode())
                try:
                    data = sock.recv(1024)
                except ConnectionResetError:
                    data = b""
            self.assertEqual(b"", data)
        finally:
            if sock is not None:
                sock.close()

    def test_oversized_headers_are_rejected(self):
        server, _ = self.start_server()
        errors = []
        original_handle_error = server.handle_error
        server.handle_error = lambda *args: (errors.append(args), original_handle_error(*args))
        with mock.patch.object(live_dashboard, "MAX_HEADER_BYTES", 512):
            for label, path, headers in (
                ("header", "/api/status", {"X-Big": "a" * 2048}),
                ("request_line", "/" + "a" * 600, {}),
            ):
                with self.subTest(case=label):
                    response, body = self.request(server, path, headers=headers)
                    self.assertEqual(431, response.status)
                    self.assertEqual(b"", body)
                    self.assertIn("nosniff", response.getheader("X-Content-Type-Options"))
                    self.assertEqual("same-origin", response.getheader("Cross-Origin-Resource-Policy"))
        self.assertEqual([], errors)

    def test_cross_site_fetch_is_forbidden(self):
        class SurfaceDashboard(_FakeDashboard):
            def status(self):
                return {"ready": True}

            def line(self, session_id=None):
                return {"total": 0}

        server, _ = self.start_server(SurfaceDashboard())
        response, body = self.request(
            server, "/api/status", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(403, response.status)
        self.assertEqual(b"", body)

        same_origin = f"http://127.0.0.1:{server.server_port}"
        for path, headers in (
            ("/api/status", {"Sec-Fetch-Site": "same-origin", "Origin": same_origin}),
            ("/", {"Sec-Fetch-Site": "none"}),
            ("/api/snapshot", {"Sec-Fetch-Site": "same-origin", "Origin": same_origin}),
            ("/api/line", {}),
        ):
            with self.subTest(path=path, headers=headers):
                ok_response, _ = self.request(server, path, headers=headers)
                self.assertEqual(200, ok_response.status)

    def test_invalid_host_on_head_and_post_is_403_with_security_headers(self):
        server, _ = self.start_server()
        for method in ("HEAD", "POST", "OPTIONS"):
            with self.subTest(method=method):
                connection = http.client.HTTPConnection(
                    "127.0.0.1", server.server_port, timeout=_WAIT_TIMEOUT)
                connection.request(method, "/", headers={"Host": "evil.example"})
                response = connection.getresponse()
                body = response.read()
                connection.close()
                self.assertEqual(403, response.status)
                self.assertEqual(b"", body)
                self.assertEqual("no-store", response.getheader("Cache-Control"))
                self.assertIn("frame-ancestors", response.getheader("Content-Security-Policy"))
                self.assertEqual("same-origin", response.getheader("Cross-Origin-Resource-Policy"))

    def test_busy_reply_finishes_writing_before_bounded_drain(self):
        request = mock.Mock()
        request.recv.side_effect = lambda size: b"x" * size
        with mock.patch.object(live_dashboard, "MAX_HEADER_BYTES", 5000), mock.patch.object(
                live_dashboard, "time") as clock:
            # Consecutive samples may be identical on a coarse Windows clock.
            clock.monotonic.return_value = 512.0
            live_dashboard.LiveDashboardServer._send_busy(request)
        request.sendall.assert_called_once()
        self.assertTrue(request.sendall.call_args.args[0].startswith(b"HTTP/1.1 503 "))
        request.shutdown.assert_called_once_with(socket.SHUT_WR)
        self.assertEqual([mock.call(4096), mock.call(904)], request.recv.call_args_list)
        self.assertLessEqual(request.settimeout.call_args.args[0], 0.1)

    def test_connection_limit_returns_503(self):
        entered = threading.Event()
        release = threading.Event()

        class BlockingDashboard(_FakeDashboard):
            def page(self, interval):
                entered.set()
                release.wait(_WAIT_TIMEOUT)
                return super().page(interval)

        with mock.patch.object(live_dashboard, "MAX_CONCURRENT_CONNECTIONS", 1):
            server, _ = self.start_server(BlockingDashboard())
            first_result = []

            def hold_slot():
                resp, _ = self.request(server, "/")
                first_result.append(resp.status)

            holder = threading.Thread(target=hold_slot, daemon=True)
            holder.start()
            try:
                self.assertTrue(entered.wait(_WAIT_TIMEOUT),
                                "first request should occupy the single slot")
                response, body = self.request(server, "/")
                self.assertEqual(503, response.status)
                self.assertEqual(b"", body)
                self.assertEqual("0", response.getheader("Content-Length"))
                self.assertEqual("no-store", response.getheader("Cache-Control"))
                self.assertEqual("same-origin", response.getheader("Cross-Origin-Resource-Policy"))
            finally:
                release.set()
                holder.join(_WAIT_TIMEOUT)
            self.assertEqual([200], first_result)

    def test_slow_server_render_is_not_cut_by_request_timeout(self):
        class SlowDashboard(_FakeDashboard):
            def page(self, interval):
                threading.Event().wait(0.3)
                return "<html>slow but complete</html>"

        with mock.patch.object(live_dashboard, "REQUEST_TIMEOUT_SECONDS", 0.15):
            server, _ = self.start_server(SlowDashboard())
            response, body = self.request(server, "/")
        self.assertEqual(200, response.status)
        self.assertIn(b"slow but complete", body)

    def test_server_is_loopback_only_and_has_private_headers(self):
        server, dashboard = self.start_server()
        self.assertEqual("127.0.0.1", server.server_address[0])
        self.assertEqual([300], dashboard.started)
        response, body = self.request(server, "/")
        self.assertEqual(200, response.status)
        self.assertEqual(b"<html>live</html>", body)
        self.assertEqual("no-store", response.getheader("Cache-Control"))
        self.assertEqual("nosniff", response.getheader("X-Content-Type-Options"))
        self.assertEqual("no-referrer", response.getheader("Referrer-Policy"))
        self.assertEqual("same-origin", response.getheader("Cross-Origin-Resource-Policy"))
        self.assertEqual("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))

    def test_page_allows_view_query_without_expanding_route_surface(self):
        server, _ = self.start_server()
        response, body = self.request(
            server,
            "/?gran=month&models=model-a&focus=2026-08",
        )
        self.assertEqual(200, response.status)
        self.assertEqual(b"<html>live</html>", body)
        response, _ = self.request(server, "/unknown?gran=month")
        self.assertEqual(404, response.status)
        response, _ = self.request(server, "/api/snapshot/extra?gran=month")
        self.assertEqual(404, response.status)

    def test_server_rejects_foreign_host_origin_and_unknown_paths(self):
        server, _ = self.start_server()
        response, _ = self.request(server, "/", {"Host": "attacker.example"})
        self.assertEqual(403, response.status)
        response, _ = self.request(server, "/", {"Origin": "https://attacker.example"})
        self.assertEqual(403, response.status)
        response, _ = self.request(server, "/../../etc/passwd")
        self.assertEqual(404, response.status)

    def test_snapshot_endpoint_uses_etag_and_304(self):
        server, dashboard = self.start_server()
        response, body = self.request(server, "/api/snapshot")
        self.assertEqual(200, response.status)
        self.assertEqual('"live-1"', response.getheader("ETag"))
        self.assertEqual("snap-1", json.loads(body)["snapshot"])
        response, body = self.request(
            server,
            "/api/snapshot",
            {"If-None-Match": '"live-1"'},
        )
        self.assertEqual(304, response.status)
        self.assertEqual(b"", body)
        self.assertEqual(2, dashboard.calls)

    def test_etag_tracks_revision_and_error_prevents_304(self):
        server, dashboard = self.start_server()
        response, body = self.request(server, "/api/snapshot")
        self.assertEqual('"live-1"', response.getheader("ETag"))
        self.assertEqual(1, json.loads(body)["revision"])
        dashboard.revision = 2
        response, _ = self.request(server, "/api/snapshot", {"If-None-Match": '"live-1"'})
        self.assertEqual(200, response.status)
        self.assertEqual('"live-2"', response.getheader("ETag"))
        # Same revision, but an error on the wire must still be delivered.
        dashboard.error = "The local log scan failed; the last successful snapshot is still shown."
        response, body = self.request(server, "/api/snapshot", {"If-None-Match": '"live-2"'})
        self.assertEqual(200, response.status)
        self.assertIn("local log scan failed", json.loads(body)["error"])

    def test_client_cancel_is_silenced_but_other_errors_propagate(self):
        dashboard = _FakeDashboard()
        server = live_dashboard.LiveDashboardServer(0, dashboard, 300)
        errors = []
        error_recorded = threading.Event()

        def record_error(*args):
            errors.append(args)
            error_recorded.set()

        server.handle_error = record_error
        # Small poll_interval so server.shutdown() returns promptly in cleanup.
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        # addCleanup runs LIFO: shutdown must precede join, or join burns its
        # whole timeout while the server thread is still serving.
        self.addCleanup(thread.join, _WAIT_TIMEOUT)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def request_quietly(path):
            try:
                self.request(server, path)
            except (http.client.HTTPException, OSError):
                pass

        broken_called = threading.Event()

        def raise_broken_pipe(*args):
            broken_called.set()
            raise BrokenPipeError("client gone")

        with mock.patch.object(dashboard, "page", side_effect=raise_broken_pipe):
            request_quietly("/")
            self.assertTrue(broken_called.wait(_WAIT_TIMEOUT))
        self.assertEqual([], errors)
        with mock.patch.object(dashboard, "page", side_effect=ValueError("boom")):
            request_quietly("/")
            self.assertTrue(error_recorded.wait(_WAIT_TIMEOUT))
        self.assertEqual(1, len(errors))

    def test_concurrent_requests_never_scan_or_rebuild(self):
        """20 threads x 50 requests per endpoint must read only the snapshot."""
        read_all_patcher = mock.patch(
            "tokens_cli.live_dashboard.readers.read_all",
            return_value=[self.record("2026-08-25")],
        )
        read_all = read_all_patcher.start()
        self.addCleanup(read_all_patcher.stop)
        dashboard = live_dashboard.LiveDashboard(["claude"], use_cache=False)
        with mock.patch.object(dashboard, "_file_signature", return_value=()), \
                mock.patch(
                    "tokens_cli.live_dashboard.dashboard_payload.build_payload",
                    wraps=dashboard_payload.build_payload,
                ) as build_payload:
            self.assertTrue(dashboard.refresh(force=True))
            read_all.reset_mock()
            build_payload.reset_mock()
            dashboard.start = lambda interval: None
            server = live_dashboard.LiveDashboardServer(0, dashboard, 300)
            # Small poll_interval so server.shutdown() returns promptly in cleanup.
            thread = threading.Thread(
                target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
            thread.start()
            # addCleanup runs LIFO: shutdown must precede join, or join burns
            # its whole timeout while the server thread is still serving.
            self.addCleanup(thread.join, _WAIT_TIMEOUT)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

            paths = (
                "/",
                "/api/status",
                "/api/snapshot?since=2026-08-01&until=2026-08-31",
            )
            barrier = threading.Barrier(20, timeout=_BLOCK_TIMEOUT)
            errors = []
            completed = [0] * 20
            started = time.perf_counter()

            def worker(index):
                barrier.wait()
                for _ in range(50):
                    for path in paths:
                        try:
                            # Generous per-request timeout so busy host scheduling
                            # over 3000 concurrent short connections does not trip
                            # spurious socket timeouts.
                            connection = http.client.HTTPConnection(
                                "127.0.0.1", server.server_port, timeout=_BLOCK_TIMEOUT)
                            try:
                                # A busy Windows runner may exhaust local socket
                                # buffers before the HTTP request is sent. Retry
                                # only connection allocation, never a request.
                                try:
                                    connection.connect()
                                except OSError as exc:
                                    if getattr(exc, "winerror", None) != 10055:
                                        raise
                                    time.sleep(0.1)
                                    connection.connect()
                                connection.request("GET", path)
                                response = connection.getresponse()
                                response.read()
                                if response.status != 200:
                                    errors.append(
                                        RuntimeError(f"unexpected status {response.status} for {path}")
                                    )
                                else:
                                    completed[index] += 1
                            finally:
                                connection.close()
                        except Exception as exc:  # pragma: no cover - diagnostic
                            errors.append(exc)

            workers = [threading.Thread(target=worker, args=(index,))
                       for index in range(20)]
            for worker_thread in workers:
                worker_thread.start()
            for worker_thread in workers:
                worker_thread.join(120)
                self.assertFalse(
                    worker_thread.is_alive(),
                    "concurrent worker failed to finish within 120s",
                )
            elapsed = time.perf_counter() - started

        self.assertEqual([], errors)
        self.assertEqual(20 * 50 * len(paths), sum(completed))
        # Normally ~4s; 120s (30x) absorbs heavy host contention while still
        # catching deadlocks or per-request full rescans.
        self.assertLess(elapsed, 120)
        self.assertEqual(0, read_all.call_count)
        self.assertEqual(0, build_payload.call_count)
        print(f"serve concurrency: read_all={read_all.call_count} "
              f"build_payload={build_payload.call_count} elapsed={elapsed:.2f}s")

    def _serve_with_failing_get(self, exc):
        dashboard = _FakeDashboard()
        server = live_dashboard.LiveDashboardServer(0, dashboard, 300)
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        stderr = io.StringIO()

        def fail(handler):
            raise exc

        with mock.patch.object(live_dashboard.LiveDashboardHandler, "_handle_get", fail), \
                mock.patch("sys.stderr", stderr):
            connection = socket.create_connection(("127.0.0.1", server.server_port), timeout=2)
            connection.sendall(
                f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{server.server_port}\r\n\r\n".encode())
            connection.settimeout(2)
            try:
                connection.recv(1)
            except OSError:
                pass
            connection.close()
            time.sleep(0.2)
        return stderr.getvalue()

    def test_macos_plain_oserror_disconnects_are_quiet(self):
        # macOS reports some torn-down sockets as plain OSError (EPROTOTYPE,
        # ENOTCONN) rather than ConnectionError subclasses.
        codes = [errno.ENOTCONN, errno.ESHUTDOWN]
        if hasattr(errno, "EPROTOTYPE"):
            codes.append(errno.EPROTOTYPE)
        for code in codes:
            with self.subTest(errno=errno.errorcode[code]):
                with self.assertLogs("tokens.live", level="DEBUG") as logs:
                    stderr = self._serve_with_failing_get(OSError(code, "teardown"))
                self.assertNotIn("Traceback", stderr)
                self.assertTrue(any("client disconnected" in line for line in logs.output))

    def test_other_oserrors_still_reach_handle_error(self):
        stderr = self._serve_with_failing_get(OSError(errno.EACCES, "real failure"))
        self.assertIn("Traceback", stderr)
        self.assertIn("real failure", stderr)

    def test_client_disconnect_mid_response_has_no_traceback(self):
        dashboard = _FakeDashboard()
        dashboard.page = lambda interval: "x" * 2_000_000
        server = live_dashboard.LiveDashboardServer(0, dashboard, 300)
        # Small poll_interval so server.shutdown() returns promptly in cleanup.
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        # addCleanup runs LIFO: shutdown must precede join, or join burns its
        # whole timeout while the server thread is still serving.
        self.addCleanup(thread.join, _WAIT_TIMEOUT)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        stderr = io.StringIO()
        with self.assertLogs("tokens.live", level="DEBUG") as logs, \
                mock.patch("sys.stderr", stderr):
            connection = socket.create_connection(
                ("127.0.0.1", server.server_port), timeout=_WAIT_TIMEOUT)
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                  struct.pack("ii", 1, 0))
            connection.sendall(
                f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{server.server_port}\r\n\r\n".encode())
            connection.close()
            deadline = time.monotonic() + _WAIT_TIMEOUT
            while (not any("client disconnected" in line for line in logs.output)
                   and time.monotonic() < deadline):
                time.sleep(0.01)
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertTrue(any("client disconnected" in line for line in logs.output))

    def test_default_server_interval_is_five_minutes(self):
        with mock.patch(
            "tokens_cli.live_dashboard.LiveDashboardServer",
            return_value=mock.sentinel.server,
        ) as server_class, mock.patch(
            "tokens_cli.live_dashboard.create_snapshot_store",
            return_value=None,
        ) as store_factory:
            server = live_dashboard.create_server(0, ["claude"])
        self.assertIs(mock.sentinel.server, server)
        self.assertEqual(300.0, server_class.call_args.args[2])
        self.assertEqual(mock.call(["claude"], None, None, anonymize=False, use_cache=True),
                         store_factory.call_args)

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_recent_endpoint_is_opt_in_read_only_and_bound_to_one_snapshot(self, read_all):
        from datetime import timezone
        with mock.patch.object(config, "TZ", timezone.utc):
            dashboard = live_dashboard.LiveDashboard(["claude"])
            # Control every publication here. The HTTP fixture normally
            # starts a separate initial scan on construction.
            with mock.patch.object(dashboard, "start"):
                server = self.start_real_server(dashboard)
            path = "/api/recent"
            self.assertEqual(json.loads(self.request(server, path)[1]), {"unavailable": "incomplete"})
            self.assertEqual(self.request(server, path, {"Host": "example.invalid"})[0].status, 403)
            self.assertEqual(self.request(server, path, {"Sec-Fetch-Site": "cross-site"})[0].status, 403)
            self.assertEqual(self.request(server, path + "?source=claude")[0].status, 400)
            row = self.record("2026-07-02", model="private-synthetic", session="hidden-synthetic", cwd=None)
            row["ts"] = "2026-07-02T10:13:00Z"
            read_all.return_value = [row]
            with mock.patch.object(dashboard, "_file_signature", return_value=("synthetic",)), \
                    mock.patch.object(live_dashboard.tasks_module, "refresh_signature", return_value=(0, ())), \
                    mock.patch.object(live_dashboard, "_utc_timestamp", return_value="2026-07-02T10:17:37+00:00") as clock:
                self.assertTrue(dashboard.refresh())
                wire = dashboard.response()["wire"]
                self.assertEqual(read_all.call_count, 1)
                response, body = self.request(server, path)
                data = json.loads(body)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertEqual(data["snapshot"], dashboard.status()["snapshot"])
                self.assertEqual(data["checked_at"], dashboard.status()["checked_at"])
                self.assertEqual(data["rows"][0][:5], [0, "2026-07-02", 0, 100, 1])
                self.assertNotIn(b"synthetic", body)
                self.assertNotIn(b"claude", body)
                self.assertNotIn("recent", dashboard.status())
                self.assertNotIn("recent", dashboard.response())
                clock.return_value = "2026-07-02T10:22:11+00:00"
                self.assertFalse(dashboard.refresh())
                self.assertEqual(dashboard.status()["scan"]["outcome"], "unchanged")
                later = json.loads(self.request(server, path)[1])
                self.assertEqual(later["end"], data["end"] + 5)
                self.assertEqual(later["rows"][0][0], 1)
                self.assertIs(wire, dashboard.response()["wire"])
                self.assertEqual(read_all.call_count, 1)
                read_all.side_effect = RuntimeError("do not publish a failed scan")
                self.assertFalse(dashboard.refresh(force=True))
                self.assertEqual(json.loads(self.request(server, path)[1]), later)
                dashboard._restored = True
                self.assertIn("unavailable", dashboard.recent())
                dashboard._restored = False
                dashboard.anonymize = True
                self.assertIn("unavailable", dashboard.recent())

    # -- refresh semantics ---------------------------------------------------
    @mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=[])
    def test_unchanged_file_signature_skips_reaggregation(self, read_all):
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", return_value=(("claude", "x", 1, 2),)):
            dashboard.refresh(force=True)
            dashboard.refresh()
        self.assertEqual(1, read_all.call_count)
        self.assertIsNotNone(dashboard.response()["wire"])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_discovering_a_cached_board_does_not_repeat_the_log_scan(self, read_all):
        tasks = live_dashboard.tasks_module
        dashboard = live_dashboard.LiveDashboard(["claude"])
        repo = str(Path(self.tmp.name) / "board")
        read_all.return_value = [self.record("2026-09-03", cwd=repo)]
        version = [100]
        cache = {"repos": {repo: {
            "signature": 100, "fetched_at": time.time(),
            "export": {"schema": 1, "tasks": []}, "error": None,
        }}}
        with mock.patch.object(dashboard, "_file_signature", return_value=("logs",)), \
                mock.patch.object(tasks, "_LAST_REPOS", ()), \
                mock.patch.object(tasks, "_candidate_repos", return_value=[repo]), \
                mock.patch.object(tasks, "_taskboard_signature", side_effect=lambda _: version[0]), \
                mock.patch.object(tasks, "_load_cache", return_value=cache), \
                mock.patch.object(tasks, "_queue_exports") as queue:
            dashboard.refresh()
            self.assertIsNone(dashboard.response()["error"])
            self.assertEqual((repo,), tasks._LAST_REPOS)
            self.assertEqual([], queue.call_args.args[0])
            dashboard.refresh()
            self.assertEqual(1, read_all.call_count)
            # Editing this board must still invalidate the snapshot even if
            # the underlying usage files have not changed at all.
            version[0] += 1
            dashboard.refresh()
            self.assertEqual(2, read_all.call_count)
            self.assertTrue(queue.call_args.args[0])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_change_after_board_lookup_is_not_absorbed_by_this_scan(self, read_all):
        tasks = live_dashboard.tasks_module
        dashboard = live_dashboard.LiveDashboard(["claude"])
        repo = str(Path(self.tmp.name) / "board")
        read_all.return_value = [self.record("2026-09-03", cwd=repo)]
        version = [10]

        def change_after_lookup(_pending):
            version[0] = 11

        with mock.patch.object(dashboard, "_file_signature", return_value=("logs",)), \
                mock.patch.object(tasks, "_LAST_REPOS", ()), \
                mock.patch.object(tasks, "_candidate_repos", return_value=[repo]), \
                mock.patch.object(tasks, "_taskboard_signature", side_effect=lambda _: version[0]), \
                mock.patch.object(tasks, "_queue_exports", side_effect=change_after_lookup):
            dashboard.refresh()
            self.assertIsNone(dashboard.response()["error"])
            self.assertEqual(11, version[0])
            dashboard.refresh()
            self.assertEqual(2, read_all.call_count)
            dashboard.refresh()
            self.assertEqual(2, read_all.call_count)
            # The export generation can advance even if the directory stamp
            # is fixed. Such a completion must be picked up exactly once.
            with mock.patch.object(tasks, "_GENERATION", tasks._GENERATION + 1):
                dashboard.refresh()
                dashboard.refresh()
                self.assertEqual(3, read_all.call_count)
            self.assertIsNone(dashboard.response()["error"])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=[])
    def test_changed_atb_state_rebuilds_with_unchanged_logs(self, read_all):
        # #40: a finished background export (or an edited .taskboard/) must
        # rebuild the task-cost block even though no usage log changed.
        dashboard = live_dashboard.LiveDashboard(["claude"])
        files = (("claude", "x", 1, 2),)
        with mock.patch.object(dashboard, "_file_signature", return_value=files), \
                mock.patch("tokens_cli.live_dashboard.tasks_module.refresh_signature",
                           side_effect=[(0, ()), (0, ()), (1, ())]):
            dashboard.refresh(force=True)
            dashboard.refresh()
            dashboard.refresh()
        self.assertEqual(2, read_all.call_count)

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_failed_refresh_keeps_last_successful_snapshot(self, read_all):
        read_all.side_effect = [[], RuntimeError("private path should not escape")]
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", side_effect=[(), (("claude", "x", 1, 2),), (("claude", "x", 1, 2),)]):
            dashboard.refresh(force=True)
            snapshot = dashboard.response()["snapshot"]
            dashboard.refresh()
            response = dashboard.response()
        self.assertEqual(snapshot, response["snapshot"])
        self.assertIn("local log scan failed", response["error"])
        self.assertNotIn("private path", response["error"])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_first_scan_failure_keeps_no_snapshot_and_generic_error(self, read_all):
        read_all.side_effect = RuntimeError("private path should not escape")
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", return_value=(("claude", "x", 1, 2),)):
            self.assertFalse(dashboard.refresh(force=True))
            response = dashboard.response()
        self.assertIsNone(response["wire"])
        self.assertIsNone(response["snapshot"])
        self.assertFalse(response["has_snapshot"])
        self.assertFalse(response["refreshing"])
        self.assertIsNone(response["checked_at"])
        self.assertIn("local log scan failed", response["error"])
        self.assertNotIn("private path", response["error"])
        self.assertIn('"has_snapshot": false', dashboard.page(300))

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_scan_failure_exposes_only_whitelisted_stage_and_codes(self, read_all):
        error = live_dashboard.readers.CollectionIncompleteError("codex", "usage_conflict")
        read_all.side_effect = error
        dashboard = live_dashboard.LiveDashboard(["claude", "codex"])
        with mock.patch.object(dashboard, "_file_signature", return_value=()):
            dashboard.refresh()
        response = dashboard.response()
        self.assertEqual({"stage": "collection", "source": "codex", "reason": "usage_conflict"},
                         response["error_details"])
        self.assertIn("no successful snapshot", response["error"])
        self.assertIn('"error_details":', dashboard.page(300))
        response["error_details"]["reason"] = "private mutation"
        self.assertEqual("usage_conflict", dashboard.response()["error_details"]["reason"])
        read_all.side_effect = None
        read_all.return_value = []
        with mock.patch.object(dashboard, "_file_signature", return_value=()):
            dashboard.refresh()
        self.assertIsNone(dashboard.response()["error_details"])

    def assert_error_details_exports(self, dashboard, expected):
        response = dashboard.response()
        status = dashboard.status()
        with mock.patch.object(live_dashboard.report_dashboard, "render_dashboard",
                               return_value="synthetic-page") as render:
            self.assertEqual("synthetic-page", dashboard.page(300))
        page_live = render.call_args.kwargs["live"]
        for exported in (response, status, page_live):
            self.assertEqual(expected, exported["error_details"])
            exported["error_details"]["reason"] = "private-copy-mutation"
        self.assertEqual(expected, dashboard.status()["error_details"])
        return response, status, page_live

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_anchor_mismatch_groups_are_projected_and_cleared(self, read_all):
        kinds = ("usage", "model", "billing", "usage_model", "usage_billing",
                 "model_billing", "usage_model_billing")
        for kind in kinds:
            with self.subTest(kind=kind):
                dashboard = live_dashboard.LiveDashboard(["codex"])
                read_all.side_effect = None
                read_all.return_value = []
                with mock.patch.object(dashboard, "_file_signature", return_value=()):
                    self.assertTrue(dashboard.refresh())
                    before = dashboard.response()
                    error = live_dashboard.readers.CollectionIncompleteError(
                        "codex", "usage_conflict", conflict_kind="legacy_anchor_mismatch")
                    error.mismatch_kind = kind
                    read_all.side_effect = error
                    with mock.patch.object(dashboard, "_file_signature", return_value=("changed",)):
                        self.assertFalse(dashboard.refresh())
                    self.assert_error_details_exports(dashboard, {
                        "stage": "collection", "source": "codex", "reason": "usage_conflict",
                        "conflict_kind": "legacy_anchor_mismatch", "mismatch_kind": kind})
                    after = dashboard.response()
                    self.assertEqual(before["wire"], after["wire"])
                    self.assertEqual(before["checked_at"], after["checked_at"])
                    read_all.side_effect = None
                    self.assertFalse(dashboard.refresh())  # Same data, successful revalidation.
                    self.assertEqual("success", dashboard.status()["scan"]["outcome"])
                    self.assertIsNone(dashboard.status()["error_details"])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_mismatch_metadata_rejects_missing_invalid_and_wrong_context(self, read_all):
        class StringSubclass(str):
            pass
        for value in (None, "private-mismatch-sentinel", [], {}, ["model"],
                      {"kind": "model"}, True, 1, StringSubclass("model"), "missing"):
            with self.subTest(value_type=type(value).__name__):
                error = live_dashboard.readers.CollectionIncompleteError(
                    "codex", "usage_conflict", conflict_kind="legacy_anchor_mismatch")
                error.mismatch_kind = value
                if value == "missing":
                    del error.mismatch_kind
                read_all.side_effect = error
                dashboard = live_dashboard.LiveDashboard(["codex"])
                with mock.patch.object(dashboard, "_file_signature", return_value=()):
                    self.assertFalse(dashboard.refresh())
                self.assert_error_details_exports(dashboard, {
                    "stage": "collection", "source": "codex", "reason": "usage_conflict",
                    "conflict_kind": "legacy_anchor_mismatch"})
        for kind in (None, "modern_response_mismatch", "legacy_cumulative_rollback",
                     "cross_file_identity_mismatch"):
            error = live_dashboard.readers.CollectionIncompleteError(
                "codex", "usage_conflict", conflict_kind=kind)
            error.mismatch_kind = "model"
            read_all.side_effect = error
            dashboard = live_dashboard.LiveDashboard(["codex"])
            with mock.patch.object(dashboard, "_file_signature", return_value=()):
                self.assertFalse(dashboard.refresh())
            self.assertNotIn("mismatch_kind", dashboard.status()["error_details"])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_four_conflict_codes_are_copied_to_all_exports_and_cleared_on_recovery(self, read_all):
        for kind in ("modern_response_mismatch", "legacy_cumulative_rollback",
                     "legacy_anchor_mismatch", "cross_file_identity_mismatch"):
            with self.subTest(kind=kind):
                error = live_dashboard.readers.CollectionIncompleteError(
                    "codex", "usage_conflict", conflict_kind=kind)
                error.private_path = "/synthetic/private-path-sentinel"
                error.identity = "private-identity-sentinel"
                error.hash = "private-hash-sentinel"
                error.token = "private-token-sentinel"
                error.args = ("private-exception-text-sentinel",)
                read_all.side_effect = error
                dashboard = live_dashboard.LiveDashboard(["codex"])
                with mock.patch.object(dashboard, "_file_signature", return_value=()):
                    self.assertFalse(dashboard.refresh())
                    expected = {"stage": "collection", "source": "codex",
                                "reason": "usage_conflict", "conflict_kind": kind}
                    self.assert_error_details_exports(dashboard, expected)
                    public = json.dumps([dashboard.response(), dashboard.status()]) + dashboard.page(300)
                    for private in (*error.args, error.private_path, error.identity,
                                    error.hash, error.token):
                        self.assertNotIn(private, public)
                    self.assertFalse(dashboard.status()["has_snapshot"])
                    self.assertIsNone(dashboard.response()["wire"])
                    self.assertIsNone(dashboard.status()["checked_at"])
                    read_all.side_effect = None
                    read_all.return_value = []
                    self.assertTrue(dashboard.refresh())
                    self.assertEqual("success", dashboard.status()["scan"]["outcome"])
                    self.assertIsNone(dashboard.response()["error_details"])
                    self.assertIsNone(dashboard.status()["error_details"])
                    self.assertFalse(dashboard.refresh())
                    self.assertEqual("unchanged", dashboard.status()["scan"]["outcome"])
                    with mock.patch.object(live_dashboard.report_dashboard, "render_dashboard") as render:
                        dashboard.page(300)
                    self.assertIsNone(render.call_args.kwargs["live"]["error_details"])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_old_exception_and_tampered_conflict_diagnostics_are_omitted(self, read_all):
        class StringSubclass(str):
            pass

        for value in (None, "private-diagnostic-sentinel", [], {},
                      ["modern_response_mismatch"], {"kind": "modern_response_mismatch"},
                      7, True, "missing-attribute", StringSubclass("modern_response_mismatch")):
            with self.subTest(value_type=type(value).__name__):
                error = live_dashboard.readers.CollectionIncompleteError("codex", "usage_conflict")
                error.conflict_kind = value
                if value == "missing-attribute":
                    del error.conflict_kind
                read_all.side_effect = error
                dashboard = live_dashboard.LiveDashboard(["codex"])
                with mock.patch.object(dashboard, "_file_signature", return_value=()):
                    self.assertFalse(dashboard.refresh())
                self.assert_error_details_exports(dashboard, {
                    "stage": "collection", "source": "codex", "reason": "usage_conflict"})
                self.assertNotIn("private-diagnostic-sentinel", dashboard.page(300))

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_conflict_kind_requires_collection_stage_and_exact_codex_reason(self, read_all):
        cases = (("collection", "claude", "usage_conflict"),
                 ("collection", "gemini", "usage_conflict"),
                 ("collection", "all", "usage_conflict"),
                 ("collection", "codex", "usage_invalid"),
                 ("discovery", "codex", "usage_conflict"),
                 ("payload", "codex", "usage_conflict"),
                 ("encoding", "codex", "usage_conflict"))
        for stage, source, reason in cases:
            with self.subTest(stage=stage, source=source, reason=reason):
                error = live_dashboard.readers.CollectionIncompleteError(source, reason)
                error.conflict_kind = "modern_response_mismatch"
                dashboard = live_dashboard.LiveDashboard(["codex"])
                target, method = {
                    "collection": (live_dashboard.readers, "read_all"),
                    "discovery": (dashboard, "_file_signature"),
                    "payload": (dashboard_payload, "build_payload"),
                    "encoding": (live_dashboard.dashboard_wire, "encode_payload"),
                }[stage]
                read_all.side_effect = None
                read_all.return_value = []
                with mock.patch.object(dashboard, "_file_signature", return_value=()), \
                        mock.patch.object(target, method, side_effect=error):
                    self.assertFalse(dashboard.refresh())
                self.assert_error_details_exports(dashboard, {
                    "stage": stage, "source": source, "reason": reason})

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_container_or_unknown_source_reason_never_breaks_error_publication(self, read_all):
        for attribute in ("source", "reason"):
            for value in ([], {}, ["codex"], {"reason": "usage_conflict"},
                          None, "private-source-reason-sentinel"):
                with self.subTest(attribute=attribute, value_type=type(value).__name__):
                    error = live_dashboard.readers.CollectionIncompleteError("codex", "usage_conflict")
                    error.conflict_kind = "modern_response_mismatch"
                    setattr(error, attribute, value)
                    read_all.side_effect = error
                    dashboard = live_dashboard.LiveDashboard(["codex"])
                    with mock.patch.object(dashboard, "_file_signature", return_value=()):
                        self.assertFalse(dashboard.refresh())
                    self.assertFalse(dashboard.status()["refreshing"])
                    self.assertEqual("failed", dashboard.status()["scan"]["outcome"])
                    self.assert_error_details_exports(dashboard, {"stage": "collection"})
                    self.assertNotIn("private-source-reason-sentinel", dashboard.page(300))

    @mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=[])
    def test_unknown_build_error_never_exposes_private_text(self, read_all):
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", return_value=()), mock.patch(
            "tokens_cli.live_dashboard.dashboard_payload.build_payload",
            side_effect=RuntimeError("/private/project secret-session"),
        ):
            dashboard.refresh()
        response = dashboard.response()
        self.assertEqual({"stage": "payload"}, response["error_details"])
        self.assertNotIn("secret-session", json.dumps(response))
        self.assertNotIn("/private/project", dashboard.page(300))

    @mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=[])
    def test_mutated_collection_codes_are_not_exposed(self, read_all):
        error = live_dashboard.readers.CollectionIncompleteError("claude", "file_changed")
        error.source = "/private/project"
        error.reason = "secret-session"
        read_all.side_effect = error
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", return_value=()):
            dashboard.refresh()
        self.assertEqual({"stage": "collection"}, dashboard.response()["error_details"])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_successful_scan_publishes_snapshot_and_checked_at(self, read_all):
        read_all.return_value = [self.record("2026-08-25")]
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", return_value=(("claude", "x", 1, 1),)):
            self.assertTrue(dashboard.refresh(force=True))
            response = dashboard.response()
        self.assertTrue(response["has_snapshot"])
        self.assertIsNotNone(response["snapshot"])
        self.assertIsNotNone(response["wire"])
        self.assertIsNone(response["error"])
        self.assertFalse(response["refreshing"])
        self.assertRegex(response["checked_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_failure_then_recovery_retries_even_when_signature_is_unchanged(self, read_all):
        read_all.side_effect = [[], RuntimeError("boom"), []]
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(
            dashboard,
            "_file_signature",
            side_effect=[
                (("claude", "x", 1, 1),),
                (("claude", "x", 2, 2),),
                (("claude", "x", 1, 1),),
            ],
        ):
            self.assertTrue(dashboard.refresh(force=True))
            self.assertFalse(dashboard.refresh())
            failed = dashboard.response()
            self.assertIn("local log scan failed", failed["error"])
            # Reverting to the last successful signature is not recovery proof:
            # a pending scan failure must retry collection before clearing error.
            self.assertFalse(dashboard.refresh())
            recovered = dashboard.response()
        self.assertEqual(3, read_all.call_count)
        self.assertIsNone(recovered["error"])
        self.assertTrue(recovered["has_snapshot"])
        self.assertIsNotNone(recovered["checked_at"])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=[])
    def test_signature_failure_is_contained_and_recovers(self, read_all):
        calls = {"n": 0}

        def signature():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("stat exploded")  # non-OSError must not escape
            return (("claude", "x", 1, 1),)

        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", side_effect=signature):
            self.assertFalse(dashboard.refresh(force=True))
            failed = dashboard.response()
            self.assertFalse(failed["refreshing"])
            self.assertIn("local log scan failed", failed["error"])
            self.assertIsNone(failed["wire"])
            self.assertTrue(dashboard.refresh(force=True))
            recovered = dashboard.response()
        self.assertIsNone(recovered["error"])
        self.assertTrue(recovered["has_snapshot"])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=[])
    def test_encode_failure_keeps_signature_for_retry(self, read_all):
        # Build the object first (the __init__ placeholder also encodes), then
        # make the encoder explode so only the scan path fails.
        dashboard = live_dashboard.LiveDashboard(["claude"])
        signature = (("claude", "x", 1, 1),)
        with mock.patch.object(dashboard, "_file_signature", return_value=signature), \
                mock.patch(
                    "tokens_cli.live_dashboard.dashboard_wire.encode_payload",
                    side_effect=RuntimeError("encoder exploded"),
                ):
            self.assertFalse(dashboard.refresh(force=True))
            self.assertIsNone(dashboard._signature)  # not advanced, so retry rescans
            failed = dashboard.response()
            self.assertFalse(failed["has_snapshot"])
            self.assertIn("local log scan failed", failed["error"])
        # With the encoder healthy again the same work succeeds and publishes.
        with mock.patch.object(dashboard, "_file_signature", return_value=signature):
            self.assertTrue(dashboard.refresh(force=True))
        self.assertTrue(dashboard.response()["has_snapshot"])
        # The stored signature is (file signature, atb refresh signature).
        self.assertEqual(signature, dashboard._signature[0])

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_anonymized_aliases_stay_stable_across_refreshes(self, read_all):
        first = self.record(
            "2026-08-25",
            session="private-session-a",
            cwd="/private/project-a",
        )
        second = self.record(
            "2026-08-26",
            model="model-b",
            session="private-session-b",
            cwd="/private/project-b",
        )
        read_all.side_effect = [[first], [first, second]]
        dashboard = live_dashboard.LiveDashboard(["claude"], anonymize=True)
        with mock.patch.object(
            dashboard,
            "_file_signature",
            side_effect=[(("claude", "x", 1, 1),), (("claude", "x", 2, 2),)],
        ), mock.patch.object(
            dashboard_payload,
            "build_payload",
            wraps=dashboard_payload.build_payload,
        ) as build_payload:
            dashboard.refresh(force=True)
            dashboard.refresh()

        first_aliases = build_payload.call_args_list[0].kwargs["aliases"]
        second_aliases = build_payload.call_args_list[1].kwargs["aliases"]
        self.assertIs(first_aliases, second_aliases)
        self.assertIs(dashboard._aliases, first_aliases)

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_fixed_until_ignores_newer_records_for_snapshot_identity(self, read_all):
        in_range = self.record("2026-08-25")
        outside_range = self.record("2026-08-26", model="model-b")
        read_all.side_effect = [[in_range], [in_range, outside_range]]
        dashboard = live_dashboard.LiveDashboard(["claude"], until="2026-08-25")
        with mock.patch.object(
            dashboard,
            "_file_signature",
            side_effect=[(("claude", "x", 1, 1),), (("claude", "x", 2, 2),)],
        ):
            self.assertTrue(dashboard.refresh(force=True))
            snapshot = dashboard._snapshot_id
            self.assertFalse(dashboard.refresh())

        self.assertEqual(snapshot, dashboard._snapshot_id)
        self.assertEqual(2, read_all.call_count)

    # -- request reads never scan --------------------------------------------
    def test_response_reads_snapshot_state_under_lock(self):
        dashboard = live_dashboard.LiveDashboard(["claude"])
        dashboard._wire = {"v": 1, "s": [], "d": {}}
        dashboard._snapshot_id = "snap-1"
        lock = mock.MagicMock()
        dashboard._lock = lock
        with mock.patch.object(dashboard, "refresh"):
            response = dashboard.response()
        self.assertEqual("snap-1", response["snapshot"])
        lock.__enter__.assert_called_once_with()
        lock.__exit__.assert_called_once()

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_page_and_response_never_scan_logs(self, read_all):
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature") as signature:
            dashboard.page(300)
            dashboard.response()
            signature.assert_not_called()
        read_all.assert_not_called()

    @mock.patch("tokens_cli.dashboard_payload.readers.session_title", return_value="")
    @mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={})
    @mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={})
    def test_placeholder_shell_never_reads_raw_titles(self, load_summaries, build_index, session_title):
        dashboard = live_dashboard.LiveDashboard(["claude"])
        dashboard.page(300)
        dashboard.response()
        load_summaries.assert_not_called()
        build_index.assert_not_called()
        session_title.assert_not_called()

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_page_and_response_return_while_scan_blocked(self, read_all):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        read_all.side_effect = self.blocking_read_all(entered, release)
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", return_value=(("claude", "x", 1, 1),)):
            worker = threading.Thread(target=lambda: dashboard.refresh(force=True), daemon=True)
            worker.start()
            self.assertTrue(entered.wait(_WAIT_TIMEOUT), "scan should reach read_all")
            started = time.monotonic()
            page = dashboard.page(300)
            response = dashboard.response()
            elapsed = time.monotonic() - started
            # Primary proof is event ordering: both calls returned while the scan
            # thread is still blocked on `release`.
            self.assertTrue(worker.is_alive(), "scan must still be blocked")
            # Normally <0.1s; 10s allows busy hosts while staying well below the 30s block.
            self.assertLess(elapsed, 10.0)
            self.assertIn("html", page.lower())
            self.assertIsNone(response["wire"])
            self.assertFalse(response["has_snapshot"])
            self.assertTrue(response["refreshing"])
            self.assertEqual(1, read_all.call_count)
            release.set()
            worker.join(_WAIT_TIMEOUT)

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_http_requests_do_not_wait_for_blocked_background_scan(self, read_all):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        read_all.side_effect = self.blocking_read_all(entered, release)
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", return_value=(("claude", "x", 1, 1),)):
            server = self.start_real_server(dashboard)
            self.assertTrue(entered.wait(_WAIT_TIMEOUT), "background scan should start immediately")

            started = time.monotonic()
            response, body = self.request(server, "/")
            page_elapsed = time.monotonic() - started
            self.assertEqual(200, response.status)
            self.assertIn(b"<html", body)
            self.assertTrue(dashboard._scan_thread.is_alive(), "scan must still be blocked")
            # Normally <0.1s; 10s allows busy hosts while staying well below the 30s block.
            self.assertLess(page_elapsed, 10.0)

            started = time.monotonic()
            response, body = self.request(server, "/api/snapshot")
            snapshot_elapsed = time.monotonic() - started
            self.assertEqual(200, response.status)
            self.assertTrue(dashboard._scan_thread.is_alive(), "scan must still be blocked")
            # Normally <0.1s; 10s allows busy hosts while staying well below the 30s block.
            self.assertLess(snapshot_elapsed, 10.0)
            payload = json.loads(body)
            self.assertIsNone(payload["wire"])
            self.assertFalse(payload["has_snapshot"])
            self.assertTrue(payload["refreshing"])
            self.assertEqual(1, read_all.call_count)
            release.set()

    # -- scan mutual exclusion -----------------------------------------------
    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_concurrent_scan_is_dropped_not_queued(self, read_all):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        read_all.side_effect = self.blocking_read_all(entered, release)
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", return_value=(("claude", "x", 1, 1),)):
            worker = threading.Thread(target=lambda: dashboard.refresh(force=True), daemon=True)
            worker.start()
            self.assertTrue(entered.wait(_WAIT_TIMEOUT))
            started = time.monotonic()
            self.assertFalse(dashboard.refresh(force=True))
            self.assertTrue(worker.is_alive(), "scan must still be blocked")
            # Normally <0.05s; 10s allows busy hosts while staying well below the 30s block.
            self.assertLess(time.monotonic() - started, 10.0)
            self.assertEqual(1, read_all.call_count)
            release.set()
            worker.join(_WAIT_TIMEOUT)

    # -- background lifecycle -------------------------------------------------
    @mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=[])
    def test_background_loop_scans_immediately_then_stops(self, read_all):
        dashboard = live_dashboard.LiveDashboard(["claude"])

        def signature():
            return (("claude", "x", time.monotonic_ns(), 0),)

        with mock.patch.object(dashboard, "_file_signature", side_effect=signature):
            started = time.monotonic()
            dashboard.start(60)
            deadline = started + _WAIT_TIMEOUT
            while read_all.call_count < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(read_all.call_count, 1)
            # Normally <0.1s; 15s allows busy hosts while still proving it did not wait the 60s interval.
            self.assertLess(time.monotonic() - started, _WAIT_TIMEOUT)
            dashboard.stop(timeout=_WAIT_TIMEOUT)
            self.assertIsNone(dashboard._scan_thread)
            settled = read_all.call_count
            time.sleep(0.2)
            self.assertEqual(settled, read_all.call_count)

            # The same instance can restart and keeps scanning on a short loop.
            dashboard.start(0.05)
            deadline = time.monotonic() + _WAIT_TIMEOUT
            while read_all.call_count < settled + 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(read_all.call_count, settled + 2)
            dashboard.stop(timeout=_WAIT_TIMEOUT)
            steady = read_all.call_count
            time.sleep(0.25)
            self.assertEqual(steady, read_all.call_count)

    @mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=[])
    def test_server_close_stops_background_scan(self, read_all):
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", return_value=(("claude", "x", 1, 1),)):
            server = live_dashboard.LiveDashboardServer(0, dashboard, 300)
            deadline = time.monotonic() + _WAIT_TIMEOUT
            while read_all.call_count < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(read_all.call_count, 1)
            server.server_close()
            self.assertIsNone(dashboard._scan_thread)
            settled = read_all.call_count
            time.sleep(0.2)
            self.assertEqual(settled, read_all.call_count)

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_background_loop_survives_signature_error(self, read_all):
        read_all.return_value = []
        calls = {"n": 0}
        first_failed = threading.Event()

        def signature():
            calls["n"] += 1
            if calls["n"] == 1:
                first_failed.set()
                raise RuntimeError("stat exploded")
            return (("claude", "x", 1, 1),)

        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch.object(dashboard, "_file_signature", side_effect=signature):
            dashboard.start(0.02)
            try:
                self.assertTrue(first_failed.wait(_WAIT_TIMEOUT), "first scan should run immediately")
                deadline = time.monotonic() + _WAIT_TIMEOUT
                while not dashboard.response()["has_snapshot"] and time.monotonic() < deadline:
                    time.sleep(0.01)
                # A later round recovered; the loop did not die on the error.
                self.assertTrue(dashboard.response()["has_snapshot"])
                self.assertIsNone(dashboard.response()["error"])
                self.assertTrue(dashboard._scan_thread.is_alive())
            finally:
                dashboard.stop(timeout=_WAIT_TIMEOUT)
        self.assertIsNone(dashboard._scan_thread)

    @mock.patch("tokens_cli.live_dashboard.readers.read_all")
    def test_blocked_stop_then_start_does_not_spawn_second_thread(self, read_all):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        read_all.side_effect = self.blocking_read_all(entered, release)
        dashboard = live_dashboard.LiveDashboard(["claude"])

        def fresh_signature():
            return (("claude", "x", time.monotonic_ns(), 0),)

        with mock.patch.object(dashboard, "_file_signature", side_effect=fresh_signature):
            dashboard.start(60)
            self.assertTrue(entered.wait(_WAIT_TIMEOUT))
            first = dashboard._scan_thread
            self.assertIsNotNone(first)
            dashboard.stop(timeout=0.05)  # returns despite the blocked scan
            self.assertTrue(first.is_alive())
            self.assertIs(dashboard._scan_thread, first)  # reference retained
            dashboard.start(60)  # must refuse instead of clearing the stop event
            self.assertIs(dashboard._scan_thread, first)
            release.set()
            first.join(_WAIT_TIMEOUT)
            self.assertFalse(first.is_alive())
            self.assertEqual(1, read_all.call_count)  # old loop exited, no rescan
            time.sleep(0.1)
            self.assertEqual(1, read_all.call_count)
            # Once the old thread is gone a fresh start works normally.
            read_all.side_effect = None
            read_all.return_value = []
            dashboard.start(0.02)
            deadline = time.monotonic() + _WAIT_TIMEOUT
            while read_all.call_count < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(read_all.call_count, 2)
            second = dashboard._scan_thread
            self.assertIsNotNone(second)
            self.assertIsNot(second, first)
            dashboard.stop(timeout=_WAIT_TIMEOUT)
            self.assertFalse(second.is_alive())

    # -- page metadata --------------------------------------------------------
    def test_live_page_enables_polling_without_changing_static_page(self):
        dashboard = live_dashboard.LiveDashboard(["claude"])
        html = dashboard.page(300)
        self.assertIn('"enabled": true', html)
        self.assertIn('"interval": 300', html)
        self.assertIn('"poll_interval": 60', html)
        self.assertIn('"has_snapshot": false', html)
        self.assertNotIn("__LIVE__", html)

    def test_page_publishes_background_and_poll_metadata(self):
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch(
            "tokens_cli.live_dashboard.report_dashboard.render_dashboard",
            return_value="<html>live</html>",
        ) as render:
            out = dashboard.page(300)
        self.assertEqual("<html>live</html>", out)
        self.assertIs(render.call_args.args[0], dashboard._placeholder_wire)
        live = render.call_args.kwargs["live"]
        self.assertTrue(live["enabled"])
        self.assertEqual(300, live["interval"])
        self.assertEqual(60, live["poll_interval"])
        self.assertFalse(live["has_snapshot"])
        self.assertFalse(live["refreshing"])
        self.assertIsNone(live["checked_at"])
        self.assertIsNone(live["error"])
        self.assertIsNone(live["snapshot"])
        self.assertEqual(0, live["revision"])
        self.assertEqual('"live-0"', live["etag"])

    def test_poll_interval_is_capped_at_sixty_seconds(self):
        dashboard = live_dashboard.LiveDashboard(["claude"])
        with mock.patch(
            "tokens_cli.live_dashboard.report_dashboard.render_dashboard",
            return_value="<html>",
        ) as render:
            dashboard.page(30)
            self.assertEqual(30, render.call_args.kwargs["live"]["poll_interval"])
            dashboard.page(900)
            self.assertEqual(60, render.call_args.kwargs["live"]["poll_interval"])

    def test_page_reflects_published_snapshot_state(self):
        dashboard = live_dashboard.LiveDashboard(["claude"])
        dashboard._wire = {"v": 1, "s": [], "d": {}}
        dashboard._snapshot_id = "snap-9"
        dashboard._has_snapshot = True
        dashboard._checked_at = "2026-10-12T08:00:00+00:00"
        dashboard._revision = 7
        with mock.patch(
            "tokens_cli.live_dashboard.report_dashboard.render_dashboard",
            return_value="<html>",
        ) as render:
            dashboard.page(300)
        self.assertIs(render.call_args.args[0], dashboard._wire)
        live = render.call_args.kwargs["live"]
        self.assertTrue(live["has_snapshot"])
        self.assertEqual("snap-9", live["snapshot"])
        self.assertEqual(7, live["revision"])
        self.assertEqual('"live-7"', live["etag"])
        self.assertEqual("2026-10-12T08:00:00+00:00", live["checked_at"])


def _line_record(day, ts, source, model, inp, out, cache_read=0, cache_write=0, thoughts=0,
                 *, uncertain=False, session=None):
    total = inp + out + cache_read + cache_write + thoughts
    parts = [0, 0, 0, 0, 0] if uncertain else [inp, out, cache_read, cache_write, thoughts]
    rec = {
        "date": day,
        "ts": ts,
        "source": source,
        "model": model,
        "input": inp,
        "output": out,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "total": total,
        "billing": {"v": 1, "uncertain": uncertain, "parts": parts},
    }
    if session is not None:
        rec["session"] = session
    return rec


class LineEndpointTests(unittest.TestCase):
    """Server-side /api/line endpoint tests using synthetic snapshots."""

    def setUp(self):
        self._orig_tz = config.TZ

    def tearDown(self):
        config.TZ = self._orig_tz

    def _start_server(self, dashboard):
        dashboard.start = lambda interval: None
        dashboard.stop = lambda timeout=None: None
        server = live_dashboard.LiveDashboardServer(0, dashboard, 300.0)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True,
        )
        thread.start()
        return server, thread

    def _stop_server(self, server, thread):
        server.shutdown()
        server.server_close()
        thread.join(5)

    def _get(self, port, path="/api/line", host=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            headers = {}
            if host is not None:
                headers["Host"] = host
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, dict(resp.getheaders()), body
        finally:
            conn.close()

    def _build_synthetic_dashboard(self, tz_name="UTC", *, prior_days=5,
                                   today_records=None, generated_dt=None):
        from datetime import datetime, timedelta, timezone
        from zoneinfo import ZoneInfo

        config.set_timezone(tz_name)
        tz = ZoneInfo(tz_name)
        now = generated_dt or datetime(2026, 12, 9, 14, 30, tzinfo=tz)
        today = now.date().isoformat()
        records = []
        for offset in range(1, prior_days + 1):
            past = now - timedelta(days=offset)
            day_str = past.date().isoformat()
            # 400k before cutoff + 200k inside cutoff hour (prorated 30/60 = 100k) => 500k at 14:30.
            records.append(_line_record(
                day_str,
                datetime(past.year, past.month, past.day, 10, 0, tzinfo=tz).isoformat(),
                "claude", "claude-sonnet-5.5", 320_000, 80_000,
            ))
            records.append(_line_record(
                day_str,
                datetime(past.year, past.month, past.day, 14, 15, tzinfo=tz).isoformat(),
                "claude", "claude-sonnet-5.5", 160_000, 40_000,
            ))
            # Later hour (18:00) must not enter the 14:30 cumulative baseline.
            records.append(_line_record(
                day_str,
                datetime(past.year, past.month, past.day, 18, 0, tzinfo=tz).isoformat(),
                "claude", "claude-sonnet-5.5", 800_000, 200_000,
            ))
        if today_records is None:
            # Today: 560k tokens (+12% vs 500k baseline at 14:30).
            # claude-sonnet-5.5: $2/M in, $10/M out -> 250k*$2 + 150k*$10 = $2.00
            # gpt-6.1-sol:       $2/M in, $10/M out -> 60k*$2 + 100k*$10 = $1.12
            # Total: $3.12, top = claude ($2.00 / $3.12 = 0.6410)
            today_records = [
                _line_record(today, datetime(2026, 12, 9, 10, 0, tzinfo=tz).isoformat(),
                             "claude", "claude-sonnet-5.5", 250_000, 150_000),
                _line_record(today, datetime(2026, 12, 9, 11, 0, tzinfo=tz).isoformat(),
                             "codex", "gpt-6.1-sol", 60_000, 100_000),
            ]
        records.extend(today_records)
        payload = dashboard_payload.build_payload(
            records,
            sources=["claude", "codex"],
            generated_at=now,
            session_titles={},
            include_quota=False,
            atb_background=True,
        )
        wire = dashboard_wire.encode_payload(payload)
        dashboard = live_dashboard.LiveDashboard(["claude", "codex"], use_cache=False)
        dashboard._wire = wire
        dashboard._has_snapshot = True
        dashboard._checked_at = now.astimezone(timezone.utc).isoformat(timespec="seconds")
        return dashboard, now

    def test_endpoint_fields_values_and_timezone_consistency(self):
        for tz_name in ("UTC", "Asia/Shanghai"):
            with self.subTest(tz=tz_name):
                dashboard, now = self._build_synthetic_dashboard(tz_name=tz_name)
                server, thread = self._start_server(dashboard)
                try:
                    status, headers, raw = self._get(server.server_port, "/api/line")
                finally:
                    self._stop_server(server, thread)

                self.assertEqual(200, status)
                self.assertIn("application/json", headers.get("Content-Type", ""))
                self.assertEqual("no-store", headers.get("Cache-Control"))
                self.assertLess(len(raw), 512)
                data = json.loads(raw.decode("utf-8"))
                self.assertTrue(data["has_snapshot"])
                self.assertEqual("2026-12-09", data["day"])
                self.assertEqual(tz_name, data["timezone"])
                self.assertAlmostEqual(3.12, data["cost_usd"], places=4)
                self.assertEqual(560_000, data["tokens"])
                self.assertEqual("claude", data["top_source"])
                self.assertEqual("Claude", data["top_source_label"])
                self.assertAlmostEqual(0.641, data["top_share"], places=3)
                self.assertEqual(0.0, data["unpriced_share"])
                self.assertAlmostEqual(12.0, data["delta_pct"], places=1)
                self.assertEqual(5, data["baseline_days"])
                self.assertEqual(now.isoformat(timespec="seconds"), data["generated_at"])

    def test_endpoint_rejects_foreign_host(self):
        dashboard, _ = self._build_synthetic_dashboard()
        server, thread = self._start_server(dashboard)
        try:
            status, _headers, _raw = self._get(server.server_port, "/api/line", host="evil.example:8765")
        finally:
            self._stop_server(server, thread)
        self.assertEqual(403, status)

    def test_endpoint_never_triggers_scan_and_caches_wire_decode(self):
        from datetime import timedelta, timezone

        dashboard, now = self._build_synthetic_dashboard()
        scan_calls = {"read_all": 0, "build_payload": 0, "file_sig": 0, "decode": 0}

        def _count_read(*args, **kwargs):
            scan_calls["read_all"] += 1
            return []

        def _count_build(*args, **kwargs):
            scan_calls["build_payload"] += 1
            return {}

        def _count_sig():
            scan_calls["file_sig"] += 1
            return ()

        orig_decode = dashboard_wire.decode_payload

        def _count_decode(wire):
            scan_calls["decode"] += 1
            return orig_decode(wire)

        dashboard._file_signature = _count_sig
        server, thread = self._start_server(dashboard)
        try:
            with mock.patch("tokens_cli.live_dashboard.readers.read_all", side_effect=_count_read), \
                    mock.patch("tokens_cli.live_dashboard.dashboard_payload.build_payload", side_effect=_count_build), \
                    mock.patch("tokens_cli.dashboard_wire.decode_payload", side_effect=_count_decode):
                for _ in range(5):
                    status, _h, raw = self._get(server.server_port, "/api/line")
                    self.assertEqual(200, status)
                    self.assertTrue(json.loads(raw)["has_snapshot"])

                later = (now + timedelta(minutes=5)).astimezone(timezone.utc)
                dashboard._checked_at = later.isoformat(timespec="seconds")
                status, _h, raw = self._get(server.server_port, "/api/line")
                self.assertEqual(200, status)
                data = json.loads(raw)
                self.assertEqual(later.isoformat(timespec="seconds"), data["generated_at"])
        finally:
            self._stop_server(server, thread)

        self.assertEqual(0, scan_calls["read_all"])
        self.assertEqual(0, scan_calls["build_payload"])
        self.assertEqual(0, scan_calls["file_sig"])
        self.assertEqual(1, scan_calls["decode"])

    def test_endpoint_without_snapshot_returns_empty_and_no_scan(self):
        dashboard = live_dashboard.LiveDashboard(["claude"], use_cache=False)
        server, thread = self._start_server(dashboard)
        try:
            with mock.patch("tokens_cli.live_dashboard.readers.read_all") as read_all:
                status, _h, raw = self._get(server.server_port, "/api/line")
                read_all.assert_not_called()
        finally:
            self._stop_server(server, thread)
        self.assertEqual(200, status)
        data = json.loads(raw)
        self.assertFalse(data["has_snapshot"])
        self.assertIsNone(data["cost_usd"])
        self.assertEqual(0, data["tokens"])
        self.assertIsNone(data["unpriced_share"])
        self.assertIsNone(data["delta_pct"])

    def test_insufficient_baseline_history_yields_null_delta(self):
        dashboard, _ = self._build_synthetic_dashboard(prior_days=2)
        summary = dashboard.line()
        self.assertIsNone(summary["delta_pct"])
        self.assertEqual(2, summary["baseline_days"])

    def test_unpriced_today_does_not_report_fake_zero_cost(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("UTC")
        today_records = [
            _line_record("2026-12-09", datetime(2026, 12, 9, 10, 0, tzinfo=tz).isoformat(),
                         "claude", "unpriced-mystery-model", 100_000, 50_000),
        ]
        dashboard, _ = self._build_synthetic_dashboard(prior_days=0, today_records=today_records)
        summary = dashboard.line()
        self.assertIsNone(summary["cost_usd"])
        self.assertEqual(150_000, summary["tokens"])
        self.assertEqual("claude", summary["top_source"])
        self.assertEqual("Claude", summary["top_source_label"])
        self.assertAlmostEqual(1.0, summary["top_share"], places=4)
        self.assertAlmostEqual(1.0, summary["unpriced_share"], places=4)

    def test_zero_usage_today_reports_zero_cost_and_no_top_source(self):
        dashboard, _ = self._build_synthetic_dashboard(prior_days=4, today_records=[])
        summary = dashboard.line()
        self.assertEqual(0.0, summary["cost_usd"])
        self.assertEqual(0, summary["tokens"])
        self.assertIsNone(summary["top_source"])
        self.assertIsNone(summary["top_share"])
        self.assertIsNone(summary["unpriced_share"])
        self.assertAlmostEqual(-100.0, summary["delta_pct"], places=1)

    def test_endpoint_session_query_from_in_memory_snapshot_and_no_scan(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        config.set_timezone("UTC")
        tz = ZoneInfo("UTC")
        # claude-sonnet-5.5: $2/M in, $10/M out.
        # sess-alpha spans 2 days:
        #   day 1: 250k in + 50k out = $0.50 + $0.50 = $1.00
        #   day 2: 500k in + 100k out = $1.00 + $1.00 = $2.00  -> total $3.00
        records = [
            _line_record(
                "2026-12-08",
                datetime(2026, 12, 8, 23, 50, tzinfo=tz).isoformat(),
                "claude", "claude-sonnet-5.5", 250_000, 50_000,
                session="sess-alpha",
            ),
            _line_record(
                "2026-12-09",
                datetime(2026, 12, 9, 0, 10, tzinfo=tz).isoformat(),
                "claude", "claude-sonnet-5.5", 500_000, 100_000,
                session="sess-alpha",
            ),
            _line_record(
                "2026-12-09",
                datetime(2026, 12, 9, 10, 0, tzinfo=tz).isoformat(),
                "claude", "unpriced-mystery-model", 100_000, 20_000,
                session="sess-unpriced",
            ),
        ]
        dashboard = live_dashboard.LiveDashboard(["claude"], use_cache=False)
        dashboard._file_signature = lambda: (("claude", "synthetic", 1, 1, None),)
        with mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=records), \
                mock.patch("tokens_cli.live_dashboard.tasks_module.refresh_signature", return_value=("none",)), \
                mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}), \
                mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}):
            dashboard.refresh()

        scan_calls = {"read_all": 0, "build_payload": 0, "file_sig": 0}

        def _fail_read(*args, **kwargs):
            scan_calls["read_all"] += 1
            return []

        def _fail_build(*args, **kwargs):
            scan_calls["build_payload"] += 1
            return {}

        def _fail_sig():
            scan_calls["file_sig"] += 1
            return ()

        dashboard._file_signature = _fail_sig
        server, thread = self._start_server(dashboard)
        try:
            with mock.patch("tokens_cli.live_dashboard.readers.read_all", side_effect=_fail_read), \
                    mock.patch("tokens_cli.live_dashboard.dashboard_payload.build_payload", side_effect=_fail_build):
                # Known priced session
                status, _h, raw = self._get(server.server_port, "/api/line?session=sess-alpha")
                self.assertEqual(200, status)
                data = json.loads(raw.decode("utf-8"))
                self.assertTrue(data["has_snapshot"])
                self.assertAlmostEqual(3.00, data["session_cost_usd"], places=4)
                self.assertEqual("tokens", data["session_cost_source"])
                self.assertNotIn("sess-alpha", raw.decode("utf-8"))

                # Unpriced session -> null (never fabricated 0)
                status, _h, raw = self._get(server.server_port, "/api/line?session=sess-unpriced")
                self.assertEqual(200, status)
                data = json.loads(raw.decode("utf-8"))
                self.assertIsNone(data["session_cost_usd"])
                self.assertIsNone(data["session_cost_source"])

                # Unknown session -> null
                status, _h, raw = self._get(server.server_port, "/api/line?session=does-not-exist")
                self.assertEqual(200, status)
                data = json.loads(raw.decode("utf-8"))
                self.assertIsNone(data["session_cost_usd"])
                self.assertIsNone(data["session_cost_source"])

                # Illegal session IDs -> null, never echo path or raw input
                for bad_query in (
                    "/api/line?session=..%2Fetc%2Fpasswd",
                    "/api/line?session=..",
                    "/api/line?session=" + "a" * 129,
                    "/api/line?session=bad%20space",
                    "/api/line?session=",
                ):
                    with self.subTest(bad_query=bad_query):
                        status, _h, raw = self._get(server.server_port, bad_query)
                        self.assertEqual(200, status)
                        body_text = raw.decode("utf-8")
                        data = json.loads(body_text)
                        self.assertIsNone(data["session_cost_usd"])
                        self.assertIsNone(data["session_cost_source"])
                        self.assertNotIn("/etc/passwd", body_text)
                        self.assertNotIn("..", body_text)

                # Plain /api/line remains unchanged (no session_cost_usd polluted into cache)
                status, _h, raw = self._get(server.server_port, "/api/line")
                self.assertEqual(200, status)
                data = json.loads(raw.decode("utf-8"))
                self.assertNotIn("session_cost_usd", data)
        finally:
            self._stop_server(server, thread)

        self.assertEqual(0, scan_calls["read_all"])
        self.assertEqual(0, scan_calls["build_payload"])
        self.assertEqual(0, scan_calls["file_sig"])

    def test_endpoint_session_query_anonymized_and_without_snapshot_returns_null(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        config.set_timezone("UTC")
        tz = ZoneInfo("UTC")

        # Without snapshot yet
        empty_dash = live_dashboard.LiveDashboard(["claude"], use_cache=False)
        server, thread = self._start_server(empty_dash)
        try:
            with mock.patch("tokens_cli.live_dashboard.readers.read_all") as read_all:
                status, _h, raw = self._get(server.server_port, "/api/line?session=sess-alpha")
                read_all.assert_not_called()
        finally:
            self._stop_server(server, thread)
        self.assertEqual(200, status)
        data = json.loads(raw.decode("utf-8"))
        self.assertFalse(data["has_snapshot"])
        self.assertIsNone(data["session_cost_usd"])
        self.assertIsNone(data["session_cost_source"])

        # Anonymized dashboard never maps real session IDs
        records = [
            _line_record(
                "2026-12-09",
                datetime(2026, 12, 9, 10, 0, tzinfo=tz).isoformat(),
                "claude", "claude-sonnet-5.5", 250_000, 50_000,
                session="sess-secret",
            ),
        ]
        anon_dash = live_dashboard.LiveDashboard(["claude"], anonymize=True, use_cache=False)
        anon_dash._file_signature = lambda: (("claude", "synthetic", 1, 1, None),)
        with mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=records), \
                mock.patch("tokens_cli.live_dashboard.tasks_module.refresh_signature", return_value=("none",)):
            anon_dash.refresh()
        summary = anon_dash.line(session_id="sess-secret")
        self.assertIsNone(summary["session_cost_usd"])
        self.assertIsNone(summary["session_cost_source"])

    def test_end_to_end_cli_stdin_session_id_only_hits_live_endpoint(self):
        import io
        import os
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tokens_cli import cli

        config.set_timezone("UTC")
        tz = ZoneInfo("UTC")
        now = datetime(2026, 12, 9, 14, 30, tzinfo=tz)
        records = [
            _line_record(
                "2026-12-09",
                datetime(2026, 12, 9, 10, 0, tzinfo=tz).isoformat(),
                "claude", "claude-sonnet-5.5", 500_000, 100_000,
                session="sess-live-42",
            ),
        ]
        dashboard = live_dashboard.LiveDashboard(["claude"], use_cache=False)
        dashboard._file_signature = lambda: (("claude", "synthetic", 1, 1, None),)
        with mock.patch("tokens_cli.live_dashboard.readers.read_all", return_value=records), \
                mock.patch("tokens_cli.live_dashboard.tasks_module.refresh_signature", return_value=("none",)), \
                mock.patch("tokens_cli.dashboard_payload.readers.load_session_summaries", return_value={}), \
                mock.patch("tokens_cli.dashboard_payload.readers.build_session_index", return_value={}):
            orig_build = dashboard_payload.build_payload
            with mock.patch(
                "tokens_cli.live_dashboard.dashboard_payload.build_payload",
                side_effect=lambda recs, **kw: orig_build(recs, generated_at=now, **kw),
            ):
                dashboard.refresh()

        server, thread = self._start_server(dashboard)
        stdout = io.StringIO()
        try:
            with mock.patch.dict(os.environ, {"TOKENS_LINE_WARN_USD": ""}), \
                    mock.patch("tokens_cli.live_dashboard.readers.read_all") as read_all, \
                    mock.patch("sys.stdout", stdout), \
                    mock.patch("sys.stdin", io.StringIO('{"session_id":"sess-live-42"}')):
                rc = cli.main(["line", "--port", str(server.server_port), "--lang", "zh", "--stdin-session"])
                read_all.assert_not_called()
        finally:
            self._stop_server(server, thread)
        self.assertEqual(0, rc)
        self.assertEqual("本会话 $2.00 · 今日 $2.00 · Claude 100%", stdout.getvalue().strip())

    def test_partial_unpriced_share_exact_and_rounding(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("UTC")
        cases = [
            ("tiny_gap", 999_999, 1, 0.000001),
            ("23pct", 770_000, 230_000, 0.23),
            ("exact_5pct", 950_000, 50_000, 0.05),
            ("below_5pct", 950_100, 49_900, 0.0499),
            ("four_decimals", 200_000, 100_000, 0.3333),
        ]
        for label, priced_tok, unpriced_tok, expected_share in cases:
            with self.subTest(case=label):
                today_records = [
                    _line_record("2026-12-09", datetime(2026, 12, 9, 10, 0, tzinfo=tz).isoformat(),
                                 "claude", "claude-sonnet-5.5", priced_tok, 0),
                    _line_record("2026-12-09", datetime(2026, 12, 9, 11, 0, tzinfo=tz).isoformat(),
                                 "codex", "gemini-4-argon-trial", unpriced_tok, 0),
                ]
                dashboard, _ = self._build_synthetic_dashboard(prior_days=0, today_records=today_records)
                summary = dashboard.line()
                self.assertIsNotNone(summary["cost_usd"])
                self.assertGreater(summary["cost_usd"], 0.0)
                self.assertEqual(priced_tok + unpriced_tok, summary["tokens"])
                self.assertEqual(expected_share, summary["unpriced_share"])

    def test_unpriced_share_reuses_unpriced_rows_criteria(self):
        from tokens_cli import line

        # A single known model (claude-sonnet-5.5) with:
        # - 500k tokens normal priced row
        # - 200k tokens uncertain=True row (unpriced)
        # - 150k tokens hidden=True row (unpriced)
        # - 150k tokens with active component whose rate is None (thoughts for claude-sonnet-5.5 -> None)
        payload = {
            "calendar_day": "2026-12-09",
            "generated": "2026-12-09T14:30:00+00:00",
            "snapshot": {"timezone": "UTC"},
            "day": [{"period": "2026-12-09", "total": 1_000_000}],
            "cost": {
                "schema": 1,
                "components": ["input", "output", "cache_read", "cache_write", "thoughts"],
                "models": [
                    {"source": "claude", "model": "claude-sonnet-5.5", "hidden": False},
                    {"source": "claude", "model": "claude-sonnet-5.5", "hidden": True},
                ],
                "rows": [
                    ["2026-12-09", 0, [500_000, 0, 0, 0, 0], 500_000, 1, False],
                    ["2026-12-09", 0, [200_000, 0, 0, 0, 0], 200_000, 1, True],
                    ["2026-12-09", 1, [150_000, 0, 0, 0, 0], 150_000, 1, False],
                    ["2026-12-09", 0, [0, 0, 0, 0, 150_000], 150_000, 1, False],
                ],
            },
        }
        summary = line.summarize_snapshot(payload)
        self.assertAlmostEqual(1.0, summary["cost_usd"], places=6)
        self.assertEqual(0.5, summary["unpriced_share"])

    def test_endpoint_reports_partial_unpriced_share_over_http(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("UTC")
        today = "2026-12-09"
        records = [
            _line_record(today, datetime(2026, 12, 9, 10, 0, tzinfo=tz).isoformat(),
                         "claude", "claude-sonnet-5.5", 250_000, 150_000),
            _line_record(today, datetime(2026, 12, 9, 11, 0, tzinfo=tz).isoformat(),
                         "codex", "mystery-model", 100_000, 0),
        ]
        dashboard, _now = self._build_synthetic_dashboard(
            tz_name="UTC", prior_days=1, today_records=records)
        server, thread = self._start_server(dashboard)
        try:
            status, _headers, raw = self._get(server.server_port, "/api/line")
        finally:
            self._stop_server(server, thread)
        self.assertEqual(200, status)
        data = json.loads(raw.decode("utf-8"))
        # Priced 400k of 500k tokens -> $2.00; 100k unpriced -> 0.2 share.
        self.assertAlmostEqual(2.0, data["cost_usd"], places=4)
        self.assertEqual(500_000, data["tokens"])
        self.assertAlmostEqual(0.2, data["unpriced_share"], places=4)




# ---------- Spend alerts (#67) ----------------------------------------------

# Synthetic rate table: $1.00 per 1M input tokens -> 1_000_000 input tokens == $1.00.
def _alert_test_rates():
    from decimal import Decimal
    return {
        "test-model": [Decimal("1"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
    }


def _alert_record(
    ts,
    usd,
    *,
    source="opencode",
    session="sess-1",
    model="test-model",
    extra=None,
):
    """Build a synthetic usage record priced at ``usd`` under ``_alert_test_rates()``."""
    from decimal import Decimal
    tokens = int(Decimal(str(usd)) * Decimal(1_000_000))
    row = {
        "source": source,
        "session": session,
        "model": model,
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


class AlertRuleEvaluationTests(unittest.TestCase):
    def setUp(self):
        from datetime import datetime, timezone
        self.now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        self.rates = _alert_test_rates()

    def test_absolute_threshold_triggers_when_exceeded_and_respects_boundary(self):
        from datetime import timedelta
        from decimal import Decimal
        records = [
            _alert_record(self.now - timedelta(minutes=10), "5.01", session="s-over"),
            _alert_record(self.now - timedelta(minutes=10), "5.00", session="s-equal"),
            _alert_record(self.now - timedelta(minutes=10), "4.99", session="s-under"),
        ]
        found = alerts.evaluate(records, self.now, rates=self.rates, absolute=Decimal("5"))
        self.assertEqual(1, len(found))
        key, cost, baseline, reason = found[0]
        self.assertEqual(("opencode", "s-over"), key)
        self.assertEqual(Decimal("5.01"), cost)
        self.assertEqual(Decimal(0), baseline)
        self.assertEqual("absolute", reason)

    def test_absolute_threshold_sums_records_within_last_60_minutes_only(self):
        from datetime import timedelta
        from decimal import Decimal
        records = [
            # Inside last 60m: $3.00 + $3.00 = $6.00 (exceeds $5.00)
            _alert_record(self.now - timedelta(minutes=59), "3.00", session="s-split"),
            _alert_record(self.now, "3.00", session="s-split"),
            # Outside last 60m: $4.00 at -61m + $2.00 at -5m -> only $2.00 in current hour
            _alert_record(self.now - timedelta(minutes=61), "4.00", session="s-old"),
            _alert_record(self.now - timedelta(minutes=5), "2.00", session="s-old"),
            # Future record ignored
            _alert_record(self.now + timedelta(minutes=5), "10.00", session="s-future"),
        ]
        found = alerts.evaluate(records, self.now, rates=self.rates, absolute=Decimal("5"))
        self.assertEqual([("opencode", "s-split")], [item[0] for item in found])
        self.assertEqual(Decimal("6.00"), found[0][1])

    def test_p99_rule_uses_14d_baseline_and_excludes_current_hour(self):
        from datetime import timedelta
        from decimal import Decimal
        # 99 baseline sessions at $1.10 and 1 outlier at $50.00 -> nearest-rank P99 is $1.10.
        records = []
        for idx in range(99):
            ts = self.now - timedelta(days=1) - timedelta(hours=idx % 200)
            records.append(_alert_record(ts, "1.10", session=f"base-{idx}"))
        records.append(_alert_record(self.now - timedelta(days=2), "50.00", session="base-outlier"))
        # Record older than 14 days must be ignored.
        records.append(_alert_record(self.now - timedelta(days=15), "999.00", session="too-old"))

        # Current hour: $3.30 == 3 * $1.10 (not exceeding) vs $8.40 (exceeds 3 * $1.10 and >= $2).
        records.append(_alert_record(self.now - timedelta(minutes=15), "3.30", session="curr-equal"))
        records.append(_alert_record(self.now - timedelta(minutes=15), "8.40", session="curr-spike"))

        found = alerts.evaluate(records, self.now, rates=self.rates, absolute=None)
        self.assertEqual(1, len(found))
        key, cost, baseline, reason = found[0]
        self.assertEqual(("opencode", "curr-spike"), key)
        self.assertEqual(Decimal("8.40"), cost)
        self.assertEqual(Decimal("1.10"), baseline)
        self.assertEqual("p99", reason)

    def test_p99_rule_enforces_two_dollar_floor(self):
        from datetime import timedelta
        # Baseline P99 = $0.50 -> 3x P99 = $1.50.
        records = [
            _alert_record(self.now - timedelta(days=2), "0.50", session="base-1"),
            _alert_record(self.now - timedelta(days=3), "0.50", session="base-2"),
            # $1.80 exceeds 3 * $0.50 ($1.50), but is below the $2.00 floor -> must NOT alert.
            _alert_record(self.now - timedelta(minutes=20), "1.80", session="below-floor"),
            # $2.00 exceeds $1.50 AND meets the $2.00 floor -> MUST alert.
            _alert_record(self.now - timedelta(minutes=20), "2.00", session="at-floor"),
        ]
        found = alerts.evaluate(records, self.now, rates=self.rates, absolute=None)
        self.assertEqual([("opencode", "at-floor")], [item[0] for item in found])
        self.assertEqual("p99", found[0][3])

    def test_p99_rule_ignores_unpriced_zero_cost_sessions_and_empty_baseline(self):
        from datetime import timedelta
        no_base = [
            _alert_record(self.now - timedelta(days=1), "10.00", model="unknown-model", session="unpriced"),
            _alert_record(self.now - timedelta(minutes=5), "50.00", session="curr"),
        ]
        self.assertEqual([], alerts.evaluate(no_base, self.now, rates=self.rates, absolute=None))

    def test_baseline_uses_peak_60m_window_not_total_multi_hour_session_spend(self):
        from datetime import timedelta
        from decimal import Decimal
        records = [
            _alert_record(self.now - timedelta(days=2) + timedelta(hours=h), "1.00", session="long-base")
            for h in range(5)
        ]
        records.append(_alert_record(self.now - timedelta(minutes=10), "4.00", session="curr"))
        found = alerts.evaluate(records, self.now, rates=self.rates, absolute=None)
        self.assertEqual(1, len(found))
        self.assertEqual(Decimal("1.00"), found[0][2])
        self.assertEqual("p99", found[0][3])

    def test_absolute_threshold_env_parsing_rejects_invalid_values(self):
        from decimal import Decimal
        import os
        for raw in ("", "   ", "0", "-3", "abc", "nan", "inf", "-inf"):
            with mock.patch.dict(os.environ, {alerts.ABSOLUTE_ENV: raw}):
                self.assertIsNone(alerts.absolute_threshold(), f"raw={raw!r}")
        with mock.patch.dict(os.environ, {alerts.ABSOLUTE_ENV: "12.50"}):
            self.assertEqual(Decimal("12.50"), alerts.absolute_threshold())


class AlertLifecycleAndPrivacyTests(unittest.TestCase):
    def setUp(self):
        from datetime import datetime, timezone
        self.now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        self.rates = _alert_test_rates()

    def test_disabled_by_default_is_strict_noop(self):
        from datetime import timedelta
        import os
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            records = [_alert_record(self.now - timedelta(minutes=5), "25.00", session="s1")]
            notifier = mock.Mock()
            for env_val in (None, "", "0", "true", "yes"):
                env = {alerts.ABSOLUTE_ENV: "5"}
                if env_val is not None:
                    env[alerts.ALERTS_ENV] = env_val
                with mock.patch.dict(os.environ, env, clear=True):
                    self.assertFalse(alerts.enabled())
                    recent = alerts.process_scan(
                        records, self.now, state_path=state_path,
                        notifier=notifier, rates=self.rates,
                    )
                self.assertEqual([], recent)
                notifier.assert_not_called()
                self.assertFalse(state_path.exists())

    def test_deduplicates_within_24h_across_restarts_and_allows_after_24h(self):
        from datetime import timedelta
        import os
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            sent = []
            env = {alerts.ALERTS_ENV: "1", alerts.ABSOLUTE_ENV: "5"}
            with mock.patch.dict(os.environ, env, clear=True):
                # Scan 1: notifies once and writes state file.
                records_1 = [_alert_record(self.now - timedelta(minutes=5), "8.40", session="sess-alpha")]
                recent_1 = alerts.process_scan(
                    records_1, self.now, state_path=state_path,
                    notifier=sent.append, rates=self.rates,
                )
                self.assertEqual(1, len(sent))
                self.assertEqual(1, len(recent_1))
                self.assertTrue(state_path.is_file())

                # Scan 2 (simulated restart, 2 hours later, same session still spending): no repeat.
                later = self.now + timedelta(hours=2)
                records_2 = [_alert_record(later - timedelta(minutes=5), "9.20", session="sess-alpha")]
                recent_2 = alerts.process_scan(
                    records_2, later, state_path=state_path,
                    notifier=sent.append, rates=self.rates,
                )
                self.assertEqual(1, len(sent))
                self.assertEqual(1, len(recent_2))

                # Scan 3 (23h59m later): still suppressed.
                almost_day = self.now + timedelta(hours=23, minutes=59)
                records_3 = [_alert_record(almost_day - timedelta(minutes=5), "9.50", session="sess-alpha")]
                alerts.process_scan(
                    records_3, almost_day, state_path=state_path,
                    notifier=sent.append, rates=self.rates,
                )
                self.assertEqual(1, len(sent))

                # Scan 4 (24h01m later): cooldown expired, may notify again.
                next_day = self.now + timedelta(hours=24, minutes=1)
                records_4 = [_alert_record(next_day - timedelta(minutes=5), "10.00", session="sess-alpha")]
                recent_4 = alerts.process_scan(
                    records_4, next_day, state_path=state_path,
                    notifier=sent.append, rates=self.rates,
                )
                self.assertEqual(2, len(sent))
                self.assertEqual(1, len(recent_4))

    def test_message_and_state_never_contain_paths_prompts_or_session_ids(self):
        from datetime import timedelta
        from decimal import Decimal
        import os
        secret_path = "/synthetic/alice/private-repo/secret.py"
        secret_cwd = "/synthetic/alice/private-repo"
        secret_session = "/synthetic/alice/private-repo/session-deadbeef.jsonl"
        secret_prompt = "TOP_SECRET_PROMPT_CONTENT_12345"

        formatted = alerts.message("opencode", Decimal("8.40"), Decimal("1.10"), "p99")
        self.assertEqual("OpenCode 会话 1 小时花了 $8.40（平时最多 $1.10）", formatted)

        sanitized = alerts.message(secret_path, Decimal("8.40"), Decimal("1.10"), "p99")
        self.assertNotIn("/synthetic/", sanitized)
        self.assertNotIn("alice", sanitized)
        self.assertNotIn("private-repo", sanitized)

        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            sent = []
            records = [
                _alert_record(self.now - timedelta(days=2), "1.10", session="base-1"),
                _alert_record(
                    self.now - timedelta(minutes=10),
                    "8.40",
                    source="opencode",
                    session=secret_session,
                    extra={
                        "cwd": secret_cwd,
                        "project": secret_cwd,
                        "path": secret_path,
                        "title": secret_prompt,
                        "prompt": secret_prompt,
                    },
                ),
            ]
            with mock.patch.dict(os.environ, {alerts.ALERTS_ENV: "1"}, clear=True):
                recent = alerts.process_scan(
                    records, self.now, state_path=state_path,
                    notifier=sent.append, rates=self.rates,
                )
            self.assertEqual(1, len(sent))
            self.assertEqual("OpenCode 会话 1 小时花了 $8.40（平时最多 $1.10）", sent[0])

            raw_disk = state_path.read_text(encoding="utf-8")
            serialized_recent = json.dumps(recent, ensure_ascii=False)
            for blob in (sent[0], serialized_recent, raw_disk):
                for needle in (secret_path, secret_cwd, secret_session, "deadbeef", secret_prompt, "/synthetic/"):
                    self.assertNotIn(needle, blob)


class AlertDeliveryAndStatusTests(unittest.TestCase):
    def test_osascript_safely_escapes_quotes_backslashes_and_control_chars(self):
        import subprocess
        payload = 'bad "quote" \\ backslash \\" & do shell script "id"\nline2\r\t\x00'
        captured = []

        def fake_run(argv, **kwargs):
            captured.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        ok = alerts.notify_macos(payload, runner=fake_run)
        self.assertTrue(ok)
        self.assertEqual(1, len(captured))
        argv, kwargs = captured[0]
        self.assertEqual(["osascript", "-e"], argv[:2])
        self.assertNotIn("shell", kwargs)
        script = argv[2]
        expected_body = (
            'bad \\"quote\\" \\\\ backslash \\\\\\" & do shell script \\"id\\"\\nline2\\r\\t'
        )
        self.assertEqual(f'display notification "{expected_body}" with title "tokens"', script)
        self.assertNotIn("\n", script)
        self.assertNotIn("\r", script)
        self.assertNotIn("\x00", script)

    def test_notify_macos_handles_failure_and_launch_error(self):
        import subprocess
        fail_run = mock.Mock(return_value=subprocess.CompletedProcess(["osascript"], 1, b"", b"err"))
        with self.assertLogs("tokens.alerts", level="WARNING"):
            self.assertFalse(alerts.notify_macos("hello", runner=fail_run))

        err_run = mock.Mock(side_effect=OSError("missing osascript"))
        with self.assertLogs("tokens.alerts", level="WARNING"):
            self.assertFalse(alerts.notify_macos("hello", runner=err_run))

    def test_non_macos_logs_only_and_never_calls_osascript(self):
        for system_name in ("Linux", "Windows"):
            with mock.patch("tokens_cli.alerts.platform.system", return_value=system_name), \
                    mock.patch("tokens_cli.alerts.notify_macos") as mac_mock:
                with self.assertLogs("tokens.alerts", level="WARNING") as logs:
                    result = alerts.default_notifier("OpenCode 会话 1 小时花了 $8.40（平时最多 $1.10）")
                self.assertFalse(result)
                mac_mock.assert_not_called()
                self.assertTrue(any("$8.40" in line for line in logs.output))

    def test_non_macos_process_scan_logs_records_recent_and_deduplicates(self):
        from datetime import datetime, timedelta, timezone
        import os
        now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        rates = _alert_test_rates()
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            records = [_alert_record(now - timedelta(minutes=5), "12.00", session="linux-s1")]
            env = {alerts.ALERTS_ENV: "1", alerts.ABSOLUTE_ENV: "5"}
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch("tokens_cli.alerts.platform.system", return_value="Linux"), \
                    mock.patch("tokens_cli.alerts.notify_macos") as mac_mock:
                with self.assertLogs("tokens.alerts", level="WARNING") as logs:
                    recent = alerts.process_scan(
                        records, now, state_path=state_path, rates=rates,
                    )
                mac_mock.assert_not_called()
                self.assertEqual(1, len(recent))
                self.assertEqual("opencode", recent[0]["source"])
                self.assertIn("$12.00", recent[0]["message"])
                self.assertTrue(any("$12.00" in line for line in logs.output))

                with mock.patch.object(alerts.LOGGER, "warning") as warn_mock:
                    recent_2 = alerts.process_scan(
                        records, now + timedelta(minutes=10),
                        state_path=state_path, rates=rates,
                    )
                warn_mock.assert_not_called()
                self.assertEqual(1, len(recent_2))

    def test_corrupt_state_file_recovers_gracefully(self):
        from datetime import datetime, timedelta, timezone
        import os
        now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        rates = _alert_test_rates()
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "alerts-v1.json"
            state_path.write_text("{corrupt json", encoding="utf-8")
            sent = []
            records = [_alert_record(now - timedelta(minutes=5), "9.00", session="s-recover")]
            env = {alerts.ALERTS_ENV: "1", alerts.ABSOLUTE_ENV: "5"}
            with mock.patch.dict(os.environ, env, clear=True):
                recent = alerts.process_scan(
                    records, now, state_path=state_path,
                    notifier=sent.append, rates=rates,
                )
            self.assertEqual(1, len(sent))
            self.assertEqual(1, len(recent))
            reloaded = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(alerts.STATE_VERSION, reloaded["v"])

    def test_live_dashboard_status_exposes_recent_alerts_without_failing_scan(self):
        dashboard = live_dashboard.LiveDashboard(["opencode"], use_cache=False)
        sample_alert = [{
            "source": "opencode",
            "label": "OpenCode",
            "cost": 8.4,
            "baseline": 1.1,
            "reason": "p99",
            "message": "OpenCode 会话 1 小时花了 $8.40（平时最多 $1.10）",
            "at": "2026-12-11T12:00:00+00:00",
        }]
        with mock.patch.object(dashboard, "_file_signature", return_value=(("f", 1, 1),)), \
                mock.patch.object(live_dashboard.tasks_module, "refresh_signature", return_value=()), \
                mock.patch.object(live_dashboard.readers, "read_all", return_value=[]), \
                mock.patch.object(live_dashboard.alerts, "process_scan", return_value=sample_alert) as proc:
            dashboard.refresh(force=True)
            proc.assert_called_once()
        status = dashboard.status()
        self.assertEqual(sample_alert, status["alerts"])
        self.assertIsNone(status["error"])

        # Alert processing failure must never fail the scan itself.
        with mock.patch.object(dashboard, "_file_signature", return_value=(("f", 2, 2),)), \
                mock.patch.object(live_dashboard.tasks_module, "refresh_signature", return_value=()), \
                mock.patch.object(live_dashboard.readers, "read_all", return_value=[]), \
                mock.patch.object(live_dashboard.alerts, "process_scan", side_effect=RuntimeError("boom")):
            dashboard.refresh(force=True)
        status_after = dashboard.status()
        self.assertEqual([], status_after["alerts"])
        self.assertIsNone(status_after["error"])

    def test_http_api_status_includes_alerts_field(self):
        sample_alert = [{
            "source": "claude",
            "label": "Claude Code",
            "cost": 6.25,
            "baseline": 1.2,
            "reason": "p99",
            "message": "Claude Code 会话 1 小时花了 $6.25（平时最多 $1.20）",
            "at": "2026-12-11T12:00:00+00:00",
        }]
        dashboard = live_dashboard.LiveDashboard(["claude"], use_cache=False)
        with dashboard._lock:
            dashboard._alerts = list(sample_alert)
        with mock.patch.object(dashboard, "start"), mock.patch.object(dashboard, "stop"):
            server = live_dashboard.LiveDashboardServer(0, dashboard, 300.0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                host, port = server.server_address
                conn = http.client.HTTPConnection(host, port, timeout=5)
                try:
                    conn.request("GET", "/api/status", headers={"Host": f"{host}:{port}"})
                    resp = conn.getresponse()
                    self.assertEqual(200, resp.status)
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(sample_alert, body["alerts"])
                finally:
                    conn.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(5)


class PricingOverridesEndpointTests(unittest.TestCase):
    """Security and live snapshot sync tests for POST /api/pricing/overrides."""

    def _make_records(self):
        return [
            {
                "source": "opencode",
                "model": "custom-sync-model",
                "ts": "2026-12-22T10:00:00+00:00",
                "date": "2026-12-22",
                "input": 1_000_000,
                "output": 500_000,
                "cache_read": 0,
                "cache_write": 0,
                "total": 1_500_000,
                "cwd": "/tmp/demo-project",
                "session": "sess-1",
                "billing": {
                    "v": 1,
                    "present": {
                        "input": True,
                        "output": True,
                        "cache_read": True,
                        "cache_write": True,
                        "thoughts": False,
                    },
                    "raw": {
                        "input": 1_000_000,
                        "output": 500_000,
                        "cache_read": 0,
                        "cache_write": 0,
                        "thoughts": 0,
                    },
                    "parts": [1_000_000, 500_000, 0, 0, 0],
                    "uncertain": False,
                    "reasons": [],
                },
            }
        ]

    def _start_server(self, anonymize=False):
        dashboard = live_dashboard.LiveDashboard(
            ["opencode"],
            anonymize=anonymize,
            use_cache=False,
        )
        with mock.patch.object(dashboard, "_file_signature", return_value=(("f", 1, 1),)), \
                mock.patch.object(live_dashboard.tasks_module, "refresh_signature", return_value=()), \
                mock.patch.object(live_dashboard.readers, "read_all", return_value=self._make_records()):
            dashboard.refresh(force=True)
        dashboard.start = lambda _interval: None
        dashboard.stop = lambda timeout=None: None
        server = live_dashboard.LiveDashboardServer(0, dashboard, 300.0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, thread, dashboard

    @staticmethod
    def _post(server, path="/api/pricing/overrides", body=None, headers=None):
        host, port = server.server_address
        req_headers = {"Host": f"{host}:{port}"}
        if headers:
            req_headers.update(headers)
        if isinstance(body, (dict, list)):
            raw = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            raw = body.encode("utf-8")
        elif isinstance(body, bytes):
            raw = body
        else:
            raw = None
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            conn.request("POST", path, body=raw, headers=req_headers)
            resp = conn.getresponse()
            data = resp.read()
            return resp, data
        finally:
            conn.close()

    def test_set_free_remove_security_and_snapshot_sync(self):
        import os
        from tokens_cli import pricing_catalog, pricing_overrides

        with tempfile.TemporaryDirectory() as tmp:
            ov_path = Path(tmp) / pricing_overrides.CACHE_NAME
            env = {
                pricing_overrides.ENV_OVERRIDES_FILE: str(ov_path),
                pricing_catalog.ENV_OFFLINE: "1",
            }
            with mock.patch.dict(os.environ, env, clear=False), \
                    mock.patch.object(pricing_catalog, "_https_get_json", side_effect=AssertionError("must be offline")):
                server, thread, dashboard = self._start_server(anonymize=False)
                try:
                    host, port = server.server_address
                    same_origin = f"http://{host}:{port}"
                    auth = {"X-Tokens-Request": "1"}
                    rev_before = dashboard.response()["revision"]

                    # Security rejections
                    r_no_csrf, b_no_csrf = self._post(
                        server,
                        body={"action": "set", "model": "custom-sync-model", "free": True},
                    )
                    self.assertEqual(403, r_no_csrf.status)
                    self.assertEqual(b"", b_no_csrf)

                    r_bad_csrf, b_bad_csrf = self._post(
                        server,
                        body={"action": "set", "model": "custom-sync-model", "free": True},
                        headers={"X-Tokens-Request": "0"},
                    )
                    self.assertEqual(403, r_bad_csrf.status)
                    self.assertEqual(b"", b_bad_csrf)

                    for sfs in ("cross-site", "same-site"):
                        r_sfs, b_sfs = self._post(
                            server,
                            body={"action": "set", "model": "custom-sync-model", "free": True},
                            headers={**auth, "Sec-Fetch-Site": sfs},
                        )
                        self.assertEqual(403, r_sfs.status, sfs)
                        self.assertEqual(b"", b_sfs)

                    r_host, _ = self._post(
                        server,
                        body={"action": "set", "model": "custom-sync-model", "free": True},
                        headers={**auth, "Host": "evil.example"},
                    )
                    self.assertEqual(403, r_host.status)

                    r_orig, _ = self._post(
                        server,
                        body={"action": "set", "model": "custom-sync-model", "free": True},
                        headers={**auth, "Origin": "http://evil.example"},
                    )
                    self.assertEqual(403, r_orig.status)

                    # Oversized body -> 413
                    big_body = json.dumps({"action": "set", "model": "m" * 5000, "free": True}).encode("utf-8")
                    r_413, b_413 = self._post(server, body=big_body, headers=auth)
                    self.assertEqual(413, r_413.status)
                    self.assertEqual("body_too_large", json.loads(b_413)["error"])
                    self.assertNotIn(str(tmp), b_413.decode("utf-8"))

                    # Raw request without Content-Length -> 400
                    sock = socket.create_connection((host, port), timeout=5)
                    try:
                        sock.sendall(
                            (
                                f"POST /api/pricing/overrides HTTP/1.1\r\n"
                                f"Host: {host}:{port}\r\n"
                                f"X-Tokens-Request: 1\r\n"
                                f"Connection: close\r\n\r\n"
                            ).encode("ascii")
                        )
                        raw_resp = b""
                        while True:
                            chunk = sock.recv(4096)
                            if not chunk:
                                break
                            raw_resp += chunk
                    finally:
                        sock.close()
                    self.assertTrue(raw_resp.startswith(b"HTTP/1.0 400 ") or raw_resp.startswith(b"HTTP/1.1 400 "))

                    # Invalid JSON / constants / validation errors -> 400 without path or traceback
                    bad_bodies = [
                        "",
                        "{bad",
                        "[]",
                        '{"action":"set","model":"x","input":1,"output":NaN}',
                        {"action": "clear", "model": "custom-sync-model"},
                        {"action": "set", "model": "custom-sync-model", "free": True, "extra": 1},
                        {"action": "set", "model": "custom-sync-model", "free": "yes"},
                        {"action": "set", "model": "", "free": True},
                        {"action": "set", "model": "bad\nmodel", "free": True},
                        {"action": "set", "model": "custom-sync-model", "input": "1"},
                        {"action": "set", "model": "custom-sync-model", "free": True, "input": "1"},
                        {"action": "set", "model": "custom-sync-model", "input": "-1", "output": "2"},
                        {"action": "set", "model": "custom-sync-model", "input": "100001", "output": "2"},
                        {"action": "set", "model": "custom-sync-model", "input": "1.1234567", "output": "2"},
                        {"action": "set", "model": "custom-sync-model", "input": "\uff11", "output": "2"},
                        {"action": "set", "model": "custom-sync-model", "input": "\u0661", "output": "2"},
                        {"action": "set", "model": "custom-sync-model", "input": True, "output": "2"},
                        {"action": "set", "model": "custom-sync-model", "input": "1", "output": "2", "cache_read": ""},
                        {"action": "remove", "model": "custom-sync-model", "extra": True},
                    ]
                    for bad in bad_bodies:
                        r_bad, b_bad = self._post(server, body=bad, headers={**auth, "Origin": same_origin})
                        self.assertEqual(400, r_bad.status, f"expected 400 for {bad!r}, got {r_bad.status}: {b_bad!r}")
                        text = b_bad.decode("utf-8")
                        self.assertNotIn("Traceback", text)
                        self.assertNotIn(str(tmp), text)
                        self.assertNotIn(str(ov_path), text)
                        self.assertFalse(json.loads(text)["ok"])
                    self.assertFalse(ov_path.exists())

                    # Valid set (custom) works even with TOKENS_OFFLINE=1
                    r_set, b_set = self._post(
                        server,
                        body={
                            "action": "set",
                            "model": "custom-sync-model",
                            "input": "2.5",
                            "output": "10",
                            "cache_read": None,
                            "cache_write": None,
                        },
                        headers={**auth, "Sec-Fetch-Site": "same-origin", "Origin": same_origin},
                    )
                    self.assertEqual(200, r_set.status)
                    set_text = b_set.decode("utf-8")
                    self.assertNotIn(str(tmp), set_text)
                    self.assertNotIn(str(ov_path), set_text)
                    set_data = json.loads(set_text)
                    self.assertTrue(set_data["ok"])
                    self.assertEqual("set", set_data["action"])
                    self.assertEqual("custom-sync-model", set_data["model"])
                    self.assertEqual(1, set_data["overrides_count"])
                    self.assertGreater(set_data["revision"], rev_before)
                    self.assertEqual(
                        ["2.5", "10", "", "", ""],
                        set_data["catalog"]["prices"]["custom-sync-model"]["rates"],
                    )
                    self.assertEqual(
                        "user_override",
                        set_data["catalog"]["prices"]["custom-sync-model"]["catalog"],
                    )
                    if os.name == "posix":
                        self.assertEqual(0o600, os.stat(ov_path).st_mode & 0o777)

                    # Immediately reflected in GET /api/snapshot
                    conn = http.client.HTTPConnection(host, port, timeout=5)
                    try:
                        conn.request("GET", "/api/snapshot", headers={"Host": f"{host}:{port}"})
                        snap_resp = conn.getresponse()
                        self.assertEqual(200, snap_resp.status)
                        snap = json.loads(snap_resp.read().decode("utf-8"))
                    finally:
                        conn.close()
                    decoded = dashboard_wire.decode_payload(snap["wire"])
                    self.assertEqual(
                        ["2.5", "10", "", "", ""],
                        decoded["pricing_catalog"]["prices"]["custom-sync-model"]["rates"],
                    )

                    # Valid set (free)
                    r_free, b_free = self._post(
                        server,
                        body={"action": "set", "model": "custom-sync-model", "free": True},
                        headers={**auth, "Sec-Fetch-Site": "same-origin", "Origin": same_origin},
                    )
                    self.assertEqual(200, r_free.status)
                    free_data = json.loads(b_free)
                    self.assertTrue(free_data["free"])
                    self.assertEqual(
                        ["0", "0", "0", "0", "0"],
                        free_data["catalog"]["prices"]["custom-sync-model"]["rates"],
                    )
                    self.assertEqual(
                        "User override (free)",
                        free_data["catalog"]["prices"]["custom-sync-model"]["tier"],
                    )

                    # Valid remove
                    r_rm, b_rm = self._post(
                        server,
                        body={"action": "remove", "model": "custom-sync-model"},
                        headers={**auth, "Sec-Fetch-Site": "same-origin", "Origin": same_origin},
                    )
                    self.assertEqual(200, r_rm.status)
                    rm_text = b_rm.decode("utf-8")
                    self.assertNotIn(str(tmp), rm_text)
                    rm_data = json.loads(rm_text)
                    self.assertTrue(rm_data["ok"])
                    self.assertTrue(rm_data["removed"])
                    self.assertEqual(0, rm_data["overrides_count"])

                    # Snapshot no longer contains custom-sync-model override
                    snap2 = dashboard_wire.decode_payload(dashboard.response()["wire"])
                    prices2 = (snap2.get("pricing_catalog") or {}).get("prices") or {}
                    self.assertNotIn("custom-sync-model", prices2)

                    # Second remove is idempotent
                    r_rm2, b_rm2 = self._post(
                        server,
                        body={"action": "remove", "model": "custom-sync-model"},
                        headers=auth,
                    )
                    self.assertEqual(200, r_rm2.status)
                    self.assertFalse(json.loads(b_rm2)["removed"])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(5)

    def test_refused_in_anonymized_live_session(self):
        import os
        from tokens_cli import pricing_overrides

        with tempfile.TemporaryDirectory() as tmp:
            ov_path = Path(tmp) / pricing_overrides.CACHE_NAME
            with mock.patch.dict(os.environ, {pricing_overrides.ENV_OVERRIDES_FILE: str(ov_path)}, clear=False):
                server, thread, _dashboard = self._start_server(anonymize=True)
                try:
                    with mock.patch.object(pricing_overrides, "set_override", side_effect=AssertionError("must not write")), \
                            mock.patch.object(pricing_overrides, "remove_override", side_effect=AssertionError("must not remove")), \
                            mock.patch.object(pricing_overrides, "load_overrides", side_effect=AssertionError("must not read")):
                        for body in (
                            {"action": "set", "model": "custom-sync-model", "free": True},
                            {"action": "remove", "model": "custom-sync-model"},
                        ):
                            resp, data = self._post(
                                server,
                                body=body,
                                headers={"X-Tokens-Request": "1"},
                            )
                            self.assertEqual(403, resp.status)
                            payload = json.loads(data)
                            self.assertFalse(payload["ok"])
                            self.assertEqual("anonymized_session", payload["error"])
                            self.assertNotIn(str(tmp), data.decode("utf-8"))
                    self.assertFalse(ov_path.exists())
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(5)


class ServiceDiagnosticsTests(unittest.TestCase):
    """Tests for `tokens service status` JSON diagnostics, health latency, and safe tail logs."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-svc-diag-")
        self.fake_home = Path(self._tmp.name) / "canary_home_user_xyz"
        self.fake_home.mkdir(parents=True, exist_ok=True)
        self._orig_run_cmd_patch = mock.patch(
            "tokens_cli.service.run_service_command",
            side_effect=AssertionError("service status must never invoke host launchctl/systemctl"),
        )
        self._orig_run_cmd_patch.start()

    def tearDown(self):
        self._orig_run_cmd_patch.stop()
        self._tmp.cleanup()

    def _install_managed_file(self, platform="macos", label=None, port=8765, run_at_load=True):
        from tokens_cli import service

        resolved_label = service.resolve_label(label, platform)
        target = service.service_file_path(platform, resolved_label, home=self.fake_home)
        target.parent.mkdir(parents=True, exist_ok=True)
        if platform == "macos":
            content = service.render_macos_plist(
                label=resolved_label,
                serve_args=["--port", str(port)],
                python_executable="/opt/venv/bin/python3",
                home=self.fake_home,
            )
            if not run_at_load:
                content = content.replace(
                    "<key>RunAtLoad</key>\n\t<true/>",
                    "<key>RunAtLoad</key>\n\t<false/>",
                )
        else:
            content = service.render_linux_unit(
                serve_args=["--port", str(port)],
                python_executable="/opt/venv/bin/python3",
            )
        target.write_text(content, encoding="utf-8")
        return target

    def _write_log(self, content):
        from tokens_cli import service

        log_path = service.macos_log_path(home=self.fake_home)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        return log_path

    def test_status_json_healthy_and_privacy_canary(self):
        from tokens_cli import service

        self._install_managed_file(platform="macos", port=9123)
        api_payload = {
            "snapshot": "snap-9",
            "has_snapshot": True,
            "refreshing": False,
            "checked_at": "2026-12-25T02:00:00+00:00",
            "error": None,
        }
        out = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(api_payload, None)), \
                mock.patch.object(service.time, "perf_counter", side_effect=[10.0, 10.01244]):
            rc = service.service_status(
                platform="darwin",
                home=self.fake_home,
                as_json=True,
                stream=out,
            )
        self.assertEqual(0, rc)
        raw = out.getvalue()
        self.assertNotIn(str(self.fake_home), raw)
        self.assertNotIn("canary_home_user_xyz", raw)
        self.assertNotIn("LaunchAgents", raw)
        self.assertNotIn("tokens-serve.log", raw)
        data = json.loads(raw)
        self.assertEqual(1, data["schema_version"])
        self.assertEqual("macos", data["platform"])
        self.assertIsNone(data["file"])
        self.assertTrue(data["installed"])
        self.assertTrue(data["running"])
        self.assertTrue(data["reachable"])
        self.assertTrue(data["auto_start"])
        self.assertEqual(9123, data["port"])
        self.assertEqual(12.4, data["health_ms"])
        self.assertEqual("healthy", data["status"])
        self.assertIsNone(data["remediation"])
        self.assertNotIn("recent_logs", data)

    def test_status_json_stopped_degraded_not_installed_unsupported(self):
        from tokens_cli import service

        # 1. not_installed (macOS)
        out = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
            rc = service.service_status(platform="darwin", home=self.fake_home, port=8765, as_json=True, stream=out)
        self.assertEqual(0, rc)
        data = json.loads(out.getvalue())
        self.assertEqual("not_installed", data["status"])
        self.assertFalse(data["installed"])
        self.assertFalse(data["auto_start"])
        self.assertFalse(data["reachable"])
        self.assertIsNone(data["health_ms"])
        self.assertIsNone(data["remediation"])

        # 2. stopped (Linux installed but unreachable)
        self._install_managed_file(platform="linux", port=8899)
        for lang, expected_phrase in (("en", "systemctl --user restart"), ("zh", "systemctl --user restart")):
            out = io.StringIO()
            with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
                rc = service.service_status(platform="linux", home=self.fake_home, lang=lang, as_json=True, stream=out)
            self.assertEqual(0, rc)
            data = json.loads(out.getvalue())
            self.assertEqual("stopped", data["status"])
            self.assertEqual("linux", data["platform"])
            self.assertTrue(data["installed"])
            self.assertTrue(data["auto_start"])
            self.assertFalse(data["reachable"])
            self.assertIsNone(data["health_ms"])
            self.assertIn(expected_phrase, data["remediation"])
            self.assertNotIn(str(self.fake_home), out.getvalue())

        # 3. degraded (installed + port conflict http_404)
        self._install_managed_file(platform="macos", port=9001)
        out = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(None, "http_404")):
            rc = service.service_status(platform="darwin", home=self.fake_home, as_json=True, stream=out)
        self.assertEqual(0, rc)
        data = json.loads(out.getvalue())
        self.assertEqual("degraded", data["status"])
        self.assertIn("lsof -i :9001", data["remediation"])
        self.assertNotIn(str(self.fake_home), out.getvalue())

        # 4. degraded (installed + reachable + scan_error with secret/path canary)
        out = io.StringIO()
        secret_err = f"failed reading {self.fake_home}/secret.json token=supersecret123"
        with mock.patch.object(
            service,
            "fetch_status",
            return_value=({"has_snapshot": False, "error": secret_err}, None),
        ), mock.patch.object(service.time, "perf_counter", side_effect=[1.0, 1.005]):
            rc = service.service_status(platform="darwin", home=self.fake_home, as_json=True, stream=out)
        self.assertEqual(0, rc)
        raw = out.getvalue()
        self.assertNotIn("canary_home_user_xyz", raw)
        self.assertNotIn("supersecret123", raw)
        data = json.loads(raw)
        self.assertEqual("degraded", data["status"])
        self.assertEqual(5.0, data["health_ms"])
        self.assertIn("<HOME>", data["scan_error"])
        self.assertIn("<REDACTED>", data["scan_error"])
        self.assertIsNotNone(data["remediation"])

        # 5. degraded (not installed + port conflict)
        out = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(None, "invalid_json")):
            rc = service.service_status(platform="darwin", home=self.fake_home, port=9999, as_json=True, stream=out)
        self.assertEqual(0, rc)
        data = json.loads(out.getvalue())
        self.assertEqual("degraded", data["status"])
        self.assertIn("lsof -i :9999", data["remediation"])

        # 6. unsupported (Windows)
        out = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
            rc = service.service_status(platform="win32", home=self.fake_home, port=8765, as_json=True, stream=out)
        self.assertEqual(0, rc)
        data = json.loads(out.getvalue())
        self.assertEqual("windows", data["platform"])
        self.assertEqual("unsupported", data["status"])
        self.assertFalse(data["auto_start"])
        self.assertIsNone(data["file"])

    def test_status_json_handles_non_finite_latency_and_run_at_load_false(self):
        from tokens_cli import service

        self._install_managed_file(platform="macos", port=8770, run_at_load=False)
        out = io.StringIO()
        with mock.patch.object(
            service,
            "fetch_status",
            return_value=({"has_snapshot": True, "checked_at": "2026-12-25T00:00:00+00:00"}, None),
        ), mock.patch.object(service.time, "perf_counter", side_effect=[float("nan"), float("inf")]):
            rc = service.service_status(platform="darwin", home=self.fake_home, as_json=True, stream=out)
        self.assertEqual(0, rc)
        data = json.loads(out.getvalue())
        self.assertFalse(data["auto_start"])
        self.assertIsNone(data["health_ms"])
        self.assertEqual("healthy", data["status"])

    def test_status_text_shows_latency_remediation_and_cp1252_safe(self):
        from tokens_cli import service

        self._install_managed_file(platform="macos", port=9200)
        # Healthy EN & ZH
        for lang, expected_latency in (("en", "reachable (12.4 ms)"), ("zh", "可达 (12.4 ms)")):
            out = io.StringIO()
            with mock.patch.object(
                service,
                "fetch_status",
                return_value=({"has_snapshot": True, "checked_at": "2026-12-25T01:02:03+00:00"}, None),
            ), mock.patch.object(service.time, "perf_counter", side_effect=[2.0, 2.0124]):
                rc = service.service_status(platform="darwin", home=self.fake_home, lang=lang, stream=out)
            self.assertEqual(0, rc)
            text = out.getvalue()
            self.assertIn(expected_latency, text)
            if lang == "en":
                self.assertIn("Running:   yes (http://127.0.0.1:9200)", text)
                text.encode("cp1252")

        # Stopped EN & ZH with remediation (never leaks numeric host uid)
        with mock.patch.object(service, "get_uid", return_value=987654):
            for lang, expected_label in (("en", "Hint:"), ("zh", "排查建议:")):
                out = io.StringIO()
                with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
                    rc = service.service_status(platform="darwin", home=self.fake_home, lang=lang, stream=out)
                self.assertEqual(0, rc)
                text = out.getvalue()
                self.assertIn(expected_label, text)
                self.assertIn("gui/$(id -u)/io.github.tokens.serve", text)
                self.assertNotIn("987654", text)
                if lang == "en":
                    text.encode("cp1252")

    def test_tail_logs_redaction_missing_empty_and_large_file(self):
        from tokens_cli import service

        # Missing log file (EN, ZH, JSON)
        for lang, phrase in (("en", "no managed log file"), ("zh", "尚未找到托管服务日志文件")):
            out = io.StringIO()
            with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
                rc = service.service_status(platform="darwin", home=self.fake_home, lang=lang, tail_logs=5, stream=out)
            self.assertEqual(0, rc)
            self.assertIn(phrase, out.getvalue())
            if lang == "en":
                out.getvalue().encode("cp1252")

        out_json = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
            rc = service.service_status(platform="darwin", home=self.fake_home, as_json=True, tail_logs=5, stream=out_json)
        self.assertEqual(0, rc)
        self.assertEqual([], json.loads(out_json.getvalue())["recent_logs"])

        # Empty log file
        self._write_log("")
        out_empty = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
            rc = service.service_status(platform="darwin", home=self.fake_home, lang="en", tail_logs=5, stream=out_empty)
        self.assertEqual(0, rc)
        self.assertIn("empty", out_empty.getvalue())

        # Redaction of paths and secrets while preserving non-secret counts
        log_lines = [
            "2026-12-25 line 1 startup",
            "2026-12-25 reading /Users/alice/docs/a.log and /home/bob/data.db",
            r"2026-12-25 win C:\Users\carol\AppData\log.txt and D:/Users/dave/file.log",
            f"2026-12-25 custom home {self.fake_home}/state.json",
            "2026-12-25 Authorization: Bearer abcdef1234567890 api_key=my_secret_key",
            "2026-12-25 keys sk-proj-1234567890abcdef ghp_1234567890abcdef123456 tokens=1234 total_tokens: 500",
        ]
        self._write_log("\n".join(log_lines) + "\n")
        out_red = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
            rc = service.service_status(platform="darwin", home=self.fake_home, as_json=True, tail_logs=5, stream=out_red)
        self.assertEqual(0, rc)
        raw = out_red.getvalue()
        for forbidden in (
            "alice",
            "bob",
            "carol",
            "dave",
            "canary_home_user_xyz",
            "abcdef1234567890",
            "my_secret_key",
            "sk-proj-1234567890abcdef",
            "ghp_1234567890abcdef123456",
            "tokens-serve.log",
        ):
            self.assertNotIn(forbidden, raw)
        recent = json.loads(raw)["recent_logs"]
        self.assertEqual(5, len(recent))
        self.assertIn("/Users/<user>", recent[0])
        self.assertIn("/home/<user>", recent[0])
        self.assertIn(r"C:\Users\<user>", recent[1])
        self.assertIn("D:/Users/<user>", recent[1])
        self.assertIn("<HOME>", recent[2])
        self.assertIn("Bearer <REDACTED>", recent[3])
        self.assertIn("api_key=<REDACTED>", recent[3])
        self.assertIn("tokens=1234", recent[4])
        self.assertIn("total_tokens: 500", recent[4])

        # Large file (> 1 MiB) tail reads only final N complete lines
        filler = ("2026-12-25 filler " + ("x" * 100) + "\n") * 12000
        expected_tail = [f"tail-entry-{i}" for i in range(1, 4)]
        self._write_log(filler + "\n".join(expected_tail) + "\n")
        out_big = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
            rc = service.service_status(platform="darwin", home=self.fake_home, as_json=True, tail_logs=3, stream=out_big)
        self.assertEqual(0, rc)
        self.assertEqual(expected_tail, json.loads(out_big.getvalue())["recent_logs"])

        # Linux journald graceful notice
        out_linux = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
            rc = service.service_status(platform="linux", home=self.fake_home, lang="en", tail_logs=10, stream=out_linux)
        self.assertEqual(0, rc)
        self.assertIn("journalctl --user -u tokens-serve.service -n 10", out_linux.getvalue())
        out_linux.getvalue().encode("cp1252")

        # Symlink log file refused safely
        log_path = service.macos_log_path(home=self.fake_home)
        secret_file = Path(self._tmp.name) / "outside_secret.txt"
        secret_file.write_text("TOP_SECRET_OUTSIDE\n", encoding="utf-8")
        log_path.unlink()
        try:
            log_path.symlink_to(secret_file)
        except OSError:
            pass
        else:
            out_sym = io.StringIO()
            with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
                rc = service.service_status(platform="darwin", home=self.fake_home, as_json=True, tail_logs=5, stream=out_sym)
            self.assertEqual(0, rc)
            self.assertNotIn("TOP_SECRET_OUTSIDE", out_sym.getvalue())
            self.assertEqual([], json.loads(out_sym.getvalue())["recent_logs"])

        # Parent directory symlink refused safely (Library/Logs -> outside_logs)
        parent_home = Path(self._tmp.name) / "parent_sym_home"
        outside_logs = Path(self._tmp.name) / "outside_logs"
        outside_logs.mkdir(parents=True, exist_ok=True)
        (outside_logs / "tokens-serve.log").write_text("CANARY_PARENT_SYMLINK_LEAK\n", encoding="utf-8")
        (parent_home / "Library").mkdir(parents=True, exist_ok=True)
        try:
            (parent_home / "Library" / "Logs").symlink_to(outside_logs)
        except OSError:
            pass
        else:
            out_psym = io.StringIO()
            with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
                rc = service.service_status(platform="darwin", home=parent_home, as_json=True, tail_logs=5, stream=out_psym)
            self.assertEqual(0, rc)
            self.assertNotIn("CANARY_PARENT_SYMLINK_LEAK", out_psym.getvalue())
            self.assertEqual([], json.loads(out_psym.getvalue())["recent_logs"])

    def test_redaction_hardened_env_json_quoted_spaces_and_short_bearer(self):
        from tokens_cli import service

        lines = [
            "OPENAI_API_KEY=custom_env_secret_999 DB_PASSWORD=hunter2_env_password MY_SECRET=topsecret_env_val",
            "APP_PASSWD=legacy_pw_val MY_AUTH_TOKEN=tok_val_abc",
            '{"api_key": "json_secret_val", "password": "json_pw_val", "total_tokens": 9900}',
            'api_key="my secret with spaces" token=\'single quoted secret\'',
            "Bearer 12345 tokens=4200 total_tokens: 9900",
        ]
        self._write_log("\n".join(lines) + "\n")
        out = io.StringIO()
        with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
            rc = service.service_status(platform="darwin", home=self.fake_home, as_json=True, tail_logs=10, stream=out)
        self.assertEqual(0, rc)
        raw = out.getvalue()
        for forbidden in (
            "custom_env_secret_999",
            "hunter2_env_password",
            "topsecret_env_val",
            "legacy_pw_val",
            "tok_val_abc",
            "json_secret_val",
            "json_pw_val",
            "my secret with spaces",
            "single quoted secret",
            "with spaces",
            "Bearer 12345",
        ):
            self.assertNotIn(forbidden, raw)
        recent = json.loads(raw)["recent_logs"]
        self.assertIn("OPENAI_API_KEY=<REDACTED>", recent[0])
        self.assertIn("DB_PASSWORD=<REDACTED>", recent[0])
        self.assertIn("MY_SECRET=<REDACTED>", recent[0])
        self.assertIn("APP_PASSWD=<REDACTED>", recent[1])
        self.assertIn("MY_AUTH_TOKEN=<REDACTED>", recent[1])
        self.assertIn('"api_key": "<REDACTED>"', recent[2])
        self.assertIn('"password": "<REDACTED>"', recent[2])
        self.assertIn('"total_tokens": 9900', recent[2])
        self.assertIn('api_key="<REDACTED>"', recent[3])
        self.assertIn("token='<REDACTED>'", recent[3])
        self.assertIn("Bearer <REDACTED>", recent[4])
        self.assertIn("tokens=4200", recent[4])
        self.assertIn("total_tokens: 9900", recent[4])

    def test_fetch_status_rejects_non_standard_nan_and_infinity(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from tokens_cli import service

        for body_bytes in (
            b'{"checked_at": NaN}',
            b'{"checked_at": Infinity}',
            b'{"checked_at": -Infinity}',
        ):
            class BadJsonHandler(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body_bytes)))
                    self.end_headers()
                    self.wfile.write(body_bytes)

                def log_message(self, *args):
                    return

            server = ThreadingHTTPServer(("127.0.0.1", 0), BadJsonHandler)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            try:
                data, err = service.fetch_status(port=server.server_port, timeout=2.0)
                self.assertIsNone(data)
                self.assertEqual("invalid_json", err)
                out = io.StringIO()
                rc = service.service_status(
                    platform="darwin",
                    home=self.fake_home,
                    port=server.server_port,
                    as_json=True,
                    stream=out,
                )
                self.assertEqual(0, rc)
                payload = json.loads(out.getvalue())
                self.assertEqual("degraded", payload["status"])
                self.assertEqual("invalid_json", payload["error"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(5)

    def test_tail_logs_cli_validation_en_and_zh(self):
        from tokens_cli import service

        # Invalid values exit 2 with single-line localized error
        for bad in ("0", "-1", "-5", "201", "abc", "3.5", ""):
            for lang in ("en", "zh"):
                stderr = io.StringIO()
                with mock.patch.object(sys, "stderr", stderr):
                    with self.assertRaises(SystemExit) as ctx:
                        service.run_cli(["service", "status", "--tail-logs", bad, "--lang", lang])
                self.assertEqual(2, ctx.exception.code)
                err_lines = stderr.getvalue().strip().splitlines()
                self.assertEqual(1, len(err_lines), f"expected single line error for {bad!r}/{lang}: {err_lines}")
                if lang == "zh":
                    self.assertIn("参数无效", err_lines[0])
                else:
                    err_lines[0].encode("cp1252")

        # Optional default without number uses DEFAULT_TAIL_LOGS
        out = io.StringIO()
        with mock.patch.object(service, "service_status", return_value=0) as mocked_status, \
                mock.patch.object(sys, "stdout", out):
            rc = service.run_cli(["service", "status", "--tail-logs", "--json"])
        self.assertEqual(0, rc)
        self.assertEqual(service.DEFAULT_TAIL_LOGS, mocked_status.call_args.kwargs["tail_logs"])
        self.assertTrue(mocked_status.call_args.kwargs["as_json"])

        # Direct helper rejects bool/non-int/out-of-range
        for bad in (True, False, 0, -1, 201, 2.5, "abc"):
            with self.assertRaises(ValueError):
                service.service_status(platform="darwin", home=self.fake_home, tail_logs=bad)


class ServiceDriftInspectorTests(unittest.TestCase):
    """Tests for read-only service drift inspection and status health metadata."""

    _ALLOWED_DRIFT_FIELDS = frozenset({
        "args",
        "env_keys",
        "interval",
        "label",
        "port",
        "program",
        "since",
        "sources",
        "timezone",
        "until",
    })

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tokens-service-drift-")
        self.root = Path(self._tmp.name)
        self.fake_home = self.root / "canary_home_alice"
        self.fake_home.mkdir(parents=True, exist_ok=True)
        self._cmd_patch = mock.patch(
            "tokens_cli.service.run_service_command",
            side_effect=AssertionError("drift/status checks must never invoke launchctl/systemctl"),
        )
        self._cmd_patch.start()

    def tearDown(self):
        self._cmd_patch.stop()
        self._tmp.cleanup()

    def _write_bytes(self, path, data):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def _write_text(self, path, text):
        return self._write_bytes(path, text.encode("utf-8"))

    def _assert_redacted_result(self, result, forbidden=()):
        self.assertEqual(
            {"exists", "managed", "valid", "in_sync", "drifted_fields"},
            set(result.keys()),
        )
        self.assertIsInstance(result["exists"], bool)
        self.assertIsInstance(result["managed"], bool)
        self.assertIsInstance(result["valid"], bool)
        self.assertIsInstance(result["in_sync"], bool)
        self.assertIsInstance(result["drifted_fields"], list)
        self.assertEqual(sorted(set(result["drifted_fields"])), result["drifted_fields"])
        for field in result["drifted_fields"]:
            self.assertIn(field, self._ALLOWED_DRIFT_FIELDS)
        serialized = json.dumps(result, allow_nan=False)
        for token in (str(self.fake_home), "canary_home_alice", *forbidden):
            if token:
                self.assertNotIn(token, serialized)

    def test_macos_in_sync_for_macos_and_darwin_aliases(self):
        from tokens_cli import service

        serve_args = service.build_serve_args(
            port=9123,
            interval=120,
            sources=["codex", "claude"],
            since="2026-11-01",
            until="2026-12-01",
            timezone="Asia/Shanghai",
            anonymize=True,
            no_cache=True,
        )
        env = {"TOKENS_THEME": "dark", "MY_API_KEY": "sk-canary-secret-123"}
        plist_path = self.fake_home / "Library" / "LaunchAgents" / "io.github.tokens.serve.plist"
        content = service.render_macos_plist(
            label="io.github.tokens.serve",
            serve_args=serve_args,
            env=env,
            python_executable="/opt/venv/bin/python3",
            home=self.fake_home,
        )
        self._write_text(plist_path, content)

        for plat in ("macos", "darwin"):
            with self.subTest(platform=plat):
                result = service.inspect_service_drift(
                    plist_path,
                    platform=plat,
                    serve_args=serve_args,
                    env=env,
                    python_executable="/opt/venv/bin/python3",
                    label="io.github.tokens.serve",
                )
                self._assert_redacted_result(result, forbidden=("MY_API_KEY", "sk-canary-secret-123", "/opt/venv"))
                self.assertEqual(
                    {
                        "exists": True,
                        "managed": True,
                        "valid": True,
                        "in_sync": True,
                        "drifted_fields": [],
                    },
                    result,
                )

    def test_macos_detects_each_drifted_field_without_leaking_values(self):
        from tokens_cli import service

        expected_args = service.build_serve_args(
            port=8765,
            interval=300,
            sources=["claude", "codex"],
            since="2026-11-01",
            until="2026-11-30",
            timezone="UTC",
        )
        actual_args = [
            "--port", "9999",
            "--interval", "60",
            "--source", "gemini",
            "--since", "2026-10-01",
            "--until", "2026-12-31",
            "--timezone", "America/New_York",
            "--anonymize",
        ]
        plist_path = self.fake_home / "Library" / "LaunchAgents" / "io.github.tokens.serve.plist"
        secret_exe = f"{self.fake_home}/private_venv/bin/python3"
        content = service.render_macos_plist(
            label="io.github.tokens.other",
            serve_args=actual_args,
            env={"SECRET_PASSWORD": "hunter2_value"},
            python_executable=secret_exe,
            home=self.fake_home,
        )
        self._write_text(plist_path, content)

        result = service.inspect_service_drift(
            plist_path,
            platform="macos",
            serve_args=expected_args,
            env={"EXPECTED_KEY": "expected_val"},
            python_executable="/opt/clean/bin/python3",
            label="io.github.tokens.serve",
        )
        self._assert_redacted_result(
            result,
            forbidden=(
                secret_exe,
                "private_venv",
                "SECRET_PASSWORD",
                "hunter2_value",
                "EXPECTED_KEY",
                "expected_val",
                "io.github.tokens.other",
                "9999",
                "America/New_York",
            ),
        )
        self.assertTrue(result["exists"])
        self.assertTrue(result["managed"])
        self.assertTrue(result["valid"])
        self.assertFalse(result["in_sync"])
        self.assertEqual(
            [
                "args",
                "env_keys",
                "interval",
                "label",
                "port",
                "program",
                "since",
                "sources",
                "timezone",
                "until",
            ],
            result["drifted_fields"],
        )

    def test_macos_env_value_change_and_arg_normalization(self):
        from tokens_cli import service

        plist_path = self.fake_home / "Library" / "LaunchAgents" / "norm.plist"
        content = service.render_macos_plist(
            label="io.github.tokens.serve",
            serve_args=["--port=8765", "--interval", "60.0", "--source", "codex", "--source", "claude"],
            env={"API_TOKEN": "old_secret_tok"},
            python_executable="/usr/bin/python3",
            home=self.fake_home,
        )
        self._write_text(plist_path, content)

        ok_result = service.inspect_service_drift(
            plist_path,
            platform="macos",
            serve_args=["--port", "8765", "--interval", "60", "--source", "claude", "--source", "codex"],
            env={"API_TOKEN": "old_secret_tok"},
            python_executable="/usr/bin/python3",
        )
        self._assert_redacted_result(ok_result, forbidden=("API_TOKEN", "old_secret_tok"))
        self.assertTrue(ok_result["in_sync"])
        self.assertEqual([], ok_result["drifted_fields"])

        drift_result = service.inspect_service_drift(
            plist_path,
            platform="macos",
            serve_args=["--port", "8765", "--interval", "60", "--source", "claude", "--source", "codex"],
            env={"API_TOKEN": "new_secret_tok"},
            python_executable="/usr/bin/python3",
        )
        self._assert_redacted_result(drift_result, forbidden=("API_TOKEN", "old_secret_tok", "new_secret_tok"))
        self.assertFalse(drift_result["in_sync"])
        self.assertEqual(["env_keys"], drift_result["drifted_fields"])

    def test_linux_systemd_roundtrip_special_chars_and_drift(self):
        from tokens_cli import service

        unit_path = self.fake_home / ".config" / "systemd" / "user" / "tokens-serve.service"
        serve_args = service.build_serve_args(
            port=8777,
            interval=45,
            sources=["claude", "opencode"],
            since="2026-10-10",
            timezone="Europe/Berlin",
            no_cache=True,
        )
        env = {
            "API_URL": "https://example.test/q?a=1%20b",
            "GREETING": 'hello "world" \\ path',
        }
        content = service.render_linux_unit(
            serve_args=serve_args,
            env=env,
            python_executable="/opt/my venv/bin/python3",
        )
        self._write_text(unit_path, content)

        in_sync = service.inspect_service_drift(
            unit_path,
            platform="linux",
            serve_args=serve_args,
            env=env,
            python_executable="/opt/my venv/bin/python3",
        )
        self._assert_redacted_result(in_sync, forbidden=("API_URL", "GREETING", "example.test", "my venv"))
        self.assertEqual(
            {
                "exists": True,
                "managed": True,
                "valid": True,
                "in_sync": True,
                "drifted_fields": [],
            },
            in_sync,
        )

        drifted = service.inspect_service_drift(
            unit_path,
            platform="linux",
            serve_args=service.build_serve_args(
                port=8765,
                interval=45,
                sources=["claude", "opencode"],
                since="2026-10-10",
                timezone="UTC",
            ),
            env={"API_URL": "https://other.test"},
            python_executable="/opt/my venv/bin/python3",
        )
        self._assert_redacted_result(drifted, forbidden=("API_URL", "GREETING", "other.test", "8777"))
        self.assertFalse(drifted["in_sync"])
        self.assertEqual(["args", "env_keys", "port", "timezone"], drifted["drifted_fields"])

    def test_unmanaged_non_tokens_program_and_missing_cases(self):
        import plistlib
        from tokens_cli import service

        res_none = service.inspect_service_drift(None, platform="macos")
        self._assert_redacted_result(res_none)
        self.assertFalse(res_none["exists"])

        missing = self.fake_home / "Library" / "LaunchAgents" / "missing.plist"
        res_missing = service.inspect_service_drift(missing, platform="macos")
        self._assert_redacted_result(res_missing)
        self.assertEqual(
            {"exists": False, "managed": False, "valid": False, "in_sync": False, "drifted_fields": []},
            res_missing,
        )

        unmanaged_plist = self.fake_home / "Library" / "LaunchAgents" / "custom.plist"
        payload = {
            "Label": "com.example.custom",
            "ProgramArguments": ["/usr/bin/python3", "-m", "other_app"],
        }
        self._write_bytes(unmanaged_plist, plistlib.dumps(payload))
        res_unmanaged = service.inspect_service_drift(
            unmanaged_plist,
            platform="macos",
            python_executable="/usr/bin/python3",
        )
        self._assert_redacted_result(res_unmanaged, forbidden=("other_app", "com.example.custom"))
        self.assertEqual(
            {
                "exists": True,
                "managed": False,
                "valid": True,
                "in_sync": False,
                "drifted_fields": ["program"],
            },
            res_unmanaged,
        )

        unmanaged_unit = self.fake_home / ".config" / "systemd" / "user" / "custom.service"
        self._write_text(
            unmanaged_unit,
            "[Service]\nExecStart=/usr/bin/python3 -m tokens_cli serve --port 8765\n",
        )
        res_unit = service.inspect_service_drift(
            unmanaged_unit,
            platform="linux",
            serve_args=["--port", "8765"],
            python_executable="/usr/bin/python3",
        )
        self._assert_redacted_result(res_unit)
        self.assertTrue(res_unit["exists"])
        self.assertFalse(res_unit["managed"])
        self.assertTrue(res_unit["valid"])
        self.assertFalse(res_unit["in_sync"])
        self.assertEqual([], res_unit["drifted_fields"])

    def test_corrupt_symlink_directory_oversized_and_unsupported_degrade_safely(self):
        import plistlib
        from tokens_cli import service

        bad_plists = [
            service.PLIST_MARKER_LINE.encode("utf-8") + b"\n<plist><broken",
            plistlib.dumps(["not-a-dict"]),
            plistlib.dumps({"Label": "io.github.tokens.serve"}),
            plistlib.dumps({"Label": "", "ProgramArguments": ["/bin/python3"]}),
            plistlib.dumps({"Label": "x", "ProgramArguments": ["/bin/python3"], "EnvironmentVariables": ["bad"]}),
            plistlib.dumps({"Label": "x", "ProgramArguments": ["/bin/python3"], "RunAtLoad": "yes"}),
        ]
        for idx, raw in enumerate(bad_plists):
            with self.subTest(bad_plist=idx):
                path = self.fake_home / f"bad_{idx}.plist"
                self._write_bytes(path, raw)
                res = service.inspect_service_drift(path, platform="macos")
                self._assert_redacted_result(res)
                self.assertTrue(res["exists"])
                self.assertFalse(res["valid"])
                self.assertFalse(res["in_sync"])
                self.assertEqual([], res["drifted_fields"])

        bad_units = [
            b"\xff\xfe\x00invalid-utf8",
            b"[Service]\nExecStart=/bin/py\x00\n",
            b"ExecStart=/bin/python3\n",
            b"[Unit]\nDescription=only unit\n",
            b"[Service]\nExecStart=\"/unterminated\n",
            b"[Service]\nExecStart=/bin/python3\nEnvironment=NO_EQUALS\n",
            b"[Service]\nExecStart=/bin/python3\nEnvironment=\"unterminated\n",
            (service.SYSTEMD_MARKER_LINE + "\n[Service]\nNoEqualsHere\n").encode("utf-8"),
        ]
        for idx, raw in enumerate(bad_units):
            with self.subTest(bad_unit=idx):
                path = self.fake_home / f"bad_{idx}.service"
                self._write_bytes(path, raw)
                res = service.inspect_service_drift(path, platform="linux")
                self._assert_redacted_result(res)
                self.assertTrue(res["exists"])
                self.assertFalse(res["valid"])
                self.assertFalse(res["in_sync"])
                self.assertEqual([], res["drifted_fields"])

        dir_path = self.fake_home / "is_a_dir.plist"
        dir_path.mkdir()
        res_dir = service.inspect_service_drift(dir_path, platform="macos")
        self._assert_redacted_result(res_dir)
        self.assertEqual(
            {"exists": True, "managed": False, "valid": False, "in_sync": False, "drifted_fields": []},
            res_dir,
        )

        big_path = self.fake_home / "big.plist"
        self._write_bytes(big_path, b"x" * (service.MAX_SERVICE_FILE_BYTES + 10))
        res_big = service.inspect_service_drift(big_path, platform="macos")
        self._assert_redacted_result(res_big)
        self.assertEqual(
            {"exists": True, "managed": False, "valid": False, "in_sync": False, "drifted_fields": []},
            res_big,
        )

        good_path = self.fake_home / "win.service"
        self._write_text(good_path, "dummy")
        res_win = service.inspect_service_drift(good_path, platform="win32")
        self._assert_redacted_result(res_win)
        self.assertEqual(
            {"exists": True, "managed": False, "valid": False, "in_sync": False, "drifted_fields": []},
            res_win,
        )

        outside = self.root / "outside_secret.plist"
        self._write_text(
            outside,
            service.render_macos_plist(
                label="io.github.tokens.serve",
                serve_args=["--port", "8765"],
                env={"SECRET": "CANARY_SYMLINK_VALUE"},
                python_executable="/usr/bin/python3",
                home=self.root,
            ),
        )
        sym_live = self.fake_home / "sym_live.plist"
        sym_dangling = self.fake_home / "sym_dangling.plist"
        try:
            sym_live.symlink_to(outside)
            sym_dangling.symlink_to(self.root / "does_not_exist.plist")
        except OSError:
            self.skipTest("symlinks not supported in this environment")
        for sym in (sym_live, sym_dangling):
            res_sym = service.inspect_service_drift(sym, platform="macos")
            self._assert_redacted_result(res_sym, forbidden=("CANARY_SYMLINK_VALUE", "outside_secret"))
            self.assertEqual(
                {"exists": True, "managed": False, "valid": False, "in_sync": False, "drifted_fields": []},
                res_sym,
            )

    def test_linux_environment_reset_and_override(self):
        from tokens_cli import service

        unit_path = self.fake_home / "reset.service"
        text = "\n".join([
            service.SYSTEMD_MARKER_LINE,
            "[Unit]",
            "Description=test",
            "[Service]",
            "ExecStart=/usr/bin/python3 -m tokens_cli serve --port 8765",
            'Environment="OLD=1"',
            "Environment=",
            'Environment="NEW=2"',
            'Environment="NEW=3"',
            "",
        ])
        self._write_text(unit_path, text)
        res = service.inspect_service_drift(
            unit_path,
            platform="linux",
            serve_args=["--port", "8765"],
            env={"NEW": "3"},
            python_executable="/usr/bin/python3",
        )
        self._assert_redacted_result(res, forbidden=("OLD", "NEW"))
        self.assertTrue(res["in_sync"])

    def test_service_status_reports_managed_file_valid_and_log_bytes_safely(self):
        import plistlib
        from tokens_cli import service

        plist_path = service.service_file_path("macos", service.DEFAULT_MACOS_LABEL, home=self.fake_home)
        log_path = service.macos_log_path(home=self.fake_home)

        def run_status(platform="darwin", home=None):
            out = io.StringIO()
            with mock.patch.object(service, "fetch_status", return_value=(None, "unreachable")):
                rc = service.service_status(
                    platform=platform,
                    home=self.fake_home if home is None else home,
                    as_json=True,
                    stream=out,
                )
            self.assertEqual(0, rc)
            raw = out.getvalue()
            self.assertNotIn("canary_home_alice", raw)
            parsed = json.loads(raw)
            json.dumps(parsed, allow_nan=False)
            return parsed

        data = run_status("darwin")
        self.assertIsNone(data["managed_file_valid"])
        self.assertIsNone(data["log_bytes"])

        self._write_text(
            plist_path,
            service.render_macos_plist(
                serve_args=["--port", "8765"],
                python_executable="/usr/bin/python3",
                home=self.fake_home,
            ),
        )
        self._write_bytes(log_path, b"")
        data = run_status("darwin")
        self.assertTrue(data["managed"])
        self.assertTrue(data["managed_file_valid"])
        self.assertEqual(0, data["log_bytes"])

        log_bytes_data = b"line one\nline two\n"
        self._write_bytes(log_path, log_bytes_data)
        data = run_status("darwin")
        self.assertEqual(len(log_bytes_data), data["log_bytes"])

        self._write_text(plist_path, f"{service.PLIST_MARKER_LINE}\n<broken xml")
        data = run_status("darwin")
        self.assertTrue(data["managed"])
        self.assertFalse(data["managed_file_valid"])

        self._write_bytes(
            plist_path,
            plistlib.dumps({"Label": "custom.app", "ProgramArguments": ["/bin/echo"]}),
        )
        data = run_status("darwin")
        self.assertFalse(data["managed"])
        self.assertIsNone(data["managed_file_valid"])

        outside_plist = self.root / "outside_managed.plist"
        self._write_text(
            outside_plist,
            service.render_macos_plist(
                serve_args=["--port", "8765"],
                python_executable="/usr/bin/python3",
                home=self.root,
            ),
        )
        outside_log = self.root / "outside.log"
        self._write_bytes(outside_log, b"secret log bytes")
        plist_path.unlink()
        log_path.unlink()
        try:
            plist_path.symlink_to(outside_plist)
            log_path.symlink_to(outside_log)
        except OSError:
            self.skipTest("symlinks not supported in this environment")
        data = run_status("darwin")
        self.assertTrue(data["file_exists"])
        self.assertFalse(data["managed"])
        self.assertFalse(data["installed"])
        self.assertFalse(data["managed_file_valid"])
        self.assertIsNone(data["log_bytes"])

        sym_home = self.root / "parent_sym_home"
        outside_agents = self.root / "outside_agents"
        outside_logs = self.root / "outside_logs"
        outside_agents.mkdir()
        outside_logs.mkdir()
        self._write_text(
            outside_agents / f"{service.DEFAULT_MACOS_LABEL}.plist",
            service.render_macos_plist(
                serve_args=["--port", "8765"],
                python_executable="/usr/bin/python3",
                home=sym_home,
            ),
        )
        self._write_bytes(outside_logs / "tokens-serve.log", b"123456")
        (sym_home / "Library").mkdir(parents=True)
        (sym_home / "Library" / "LaunchAgents").symlink_to(outside_agents)
        (sym_home / "Library" / "Logs").symlink_to(outside_logs)
        data = run_status("darwin", home=sym_home)
        self.assertFalse(data["file_exists"])
        self.assertFalse(data["managed"])
        self.assertFalse(data["installed"])
        self.assertFalse(data["managed_file_valid"])
        self.assertIsNone(data["log_bytes"])

        linux_unit = service.service_file_path("linux", service.DEFAULT_LINUX_UNIT, home=self.fake_home)
        self._write_text(
            linux_unit,
            service.render_linux_unit(serve_args=["--port", "8765"], python_executable="/usr/bin/python3"),
        )
        data = run_status("linux")
        self.assertTrue(data["managed_file_valid"])
        self.assertIsNone(data["log_bytes"])

        self._write_text(linux_unit, f"{service.SYSTEMD_MARKER_LINE}\n[Service]\nExecStart=\"/bad\n")
        data = run_status("linux")
        self.assertTrue(data["managed"])
        self.assertFalse(data["managed_file_valid"])
        self.assertIsNone(data["log_bytes"])

        data = run_status("win32")
        self.assertIsNone(data["managed_file_valid"])
        self.assertIsNone(data["log_bytes"])

    def test_status_cli_options_unchanged(self):
        import re
        from tokens_cli import service

        parser = service.build_parser("en")
        out = io.StringIO()
        with mock.patch.object(service.sys, "stdout", out):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args(["status", "--help"])
        self.assertEqual(0, ctx.exception.code)
        flags = set(re.findall(r"(?<![A-Za-z0-9-])--[a-z][a-z0-9-]*", out.getvalue()))
        self.assertEqual({"--label", "--port", "--json", "--tail-logs", "--lang", "--help"}, flags)


if __name__ == "__main__":
    unittest.main()
