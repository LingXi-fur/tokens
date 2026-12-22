from __future__ import annotations

from tests import _hermetic  # noqa: F401
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest import mock

from tokens_cli import antigravity_usage


def _encode_varint(value: int) -> bytes:
    parts = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            parts.append(byte | 0x80)
        else:
            parts.append(byte)
            break
    return bytes(parts)


def _pb_varint(field_num: int, value: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(value)


def _pb_bytes(field_num: int, payload: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload


def _pb_str(field_num: int, text: str) -> bytes:
    return _pb_bytes(field_num, text.encode("utf-8"))


def _make_step_metadata(unix_sec: int, tool: str | None = None,
                        args: dict | None = None) -> bytes:
    fields = bytearray(_pb_bytes(1, _pb_varint(1, unix_sec)))
    if tool is not None:
        call = bytearray(_pb_str(2, tool))
        if args is not None:
            call.extend(_pb_str(3, json.dumps(args, ensure_ascii=False)))
        fields.extend(_pb_bytes(4, bytes(call)))
    return bytes(fields)


def _make_text_metadata(unix_sec: int, text: str) -> bytes:
    return _pb_bytes(1, _pb_varint(1, unix_sec)) + _pb_str(20, text)


def _make_file_link_payload(url: str) -> bytes:
    """step_payload.140.2.3.9.2.1 = file link of the operated file."""
    link = _pb_str(1, url)
    view = _pb_bytes(9, _pb_bytes(2, link))
    return _pb_bytes(140, _pb_bytes(2, _pb_bytes(3, view)))


def _make_arg_payload(values: dict[str, str]) -> bytes:
    """step_payload.140.1 argument map (repeated key=1, value=2 entries)."""
    entries = b"".join(_pb_str(1, key) + _pb_str(2, value)
                       for key, value in values.items())
    return _pb_bytes(140, _pb_bytes(1, entries))


def _make_gen_data(
    *,
    model: str | None = "gemini-4-hydrogen",
    inp: int = 100,
    outp: int = 40,
    cache_read: int = 500,
    thought_split: int = 15,
    text_split: int = 25,
    include_usage: bool = True,
    request_id: str | None = "req-1",
    cascade_id: str | None = "cas-1",
    last_step_index: str | None = "0",
) -> bytes:
    inner = bytearray()
    if include_usage:
        usage = bytearray()
        usage.extend(_pb_varint(1, 7))  # model enum
        usage.extend(_pb_varint(2, inp))
        usage.extend(_pb_varint(3, outp))
        usage.extend(_pb_varint(5, cache_read))
        usage.extend(_pb_varint(6, 24))
        usage.extend(_pb_varint(9, thought_split))
        usage.extend(_pb_varint(10, text_split))
        inner.extend(_pb_bytes(4, bytes(usage)))
    if model is not None:
        inner.extend(_pb_str(19, model))
    kvs = []
    if request_id is not None:
        kvs.append(("request_id", request_id))
    if cascade_id is not None:
        kvs.append(("cascade_id", cascade_id))
    if last_step_index is not None:
        kvs.append(("last_step_index", last_step_index))
    for k, v in kvs:
        inner.extend(_pb_bytes(20, _pb_str(1, k) + _pb_str(2, v)))
    return _pb_bytes(1, bytes(inner))


def _create_db(path: str, steps: list[tuple[int, bytes]], gens: list[tuple[int, bytes]],
               wal: bool = False, payloads: dict[int, bytes] | None = None):
    con = sqlite3.connect(path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE steps (idx INTEGER, step_payload BLOB, metadata BLOB, render_info BLOB)")
    con.execute("CREATE TABLE gen_metadata (idx INTEGER, data BLOB, size INTEGER)")
    for idx, meta in steps:
        payload = (payloads or {}).get(idx, b"secret-payload")
        con.execute(
            "INSERT INTO steps (idx, step_payload, metadata, render_info) VALUES (?, ?, ?, ?)",
            (idx, payload, meta, b"secret-render"),
        )
    for idx, data in gens:
        con.execute(
            "INSERT INTO gen_metadata (idx, data, size) VALUES (?, ?, ?)",
            (idx, data, len(data)),
        )
    con.commit()
    return con


class AntigravityUsageTests(unittest.TestCase):
    def setUp(self):
        self._orig_missing = antigravity_usage.MISSING_TIME_COUNT
        antigravity_usage.MISSING_TIME_COUNT = 0

    def tearDown(self):
        antigravity_usage.MISSING_TIME_COUNT = self._orig_missing

    def test_parse_normal_record_and_no_double_count_subfields(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "conv-1.db")
            con = _create_db(
                db_path,
                steps=[(0, _make_step_metadata(1794600000))],
                gens=[(0, _make_gen_data(
                    model="gemini-4-hydrogen",
                    inp=120,
                    outp=45,
                    cache_read=800,
                    thought_split=20,
                    text_split=25,
                    request_id="req-a",
                    cascade_id="cas-xyz",
                    last_step_index="0",
                ))],
            )
            con.close()

            records = antigravity_usage.parse(db_path)
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual(rec["source"], "antigravity")
            self.assertEqual(rec["model"], "gemini-4-hydrogen")
            self.assertEqual(rec["input"], 120)
            self.assertEqual(rec["output"], 45)  # 1.4.9/1.4.10 not double-counted
            self.assertEqual(rec["cache_read"], 800)
            self.assertEqual(rec["cache_write"], 0)
            self.assertEqual(rec["total"], 120 + 45 + 800)
            self.assertEqual(rec["session"], "cas-xyz")
            self.assertIsNone(rec["cwd"])
            self.assertIsInstance(rec["billing"], dict)
            self.assertEqual(rec["billing"]["parts"], [120, 45, 800, 0, 0])
            self.assertFalse(rec["billing"]["uncertain"])
            self.assertEqual(rec["ts"], "2026-11-13T20:00:00Z")
            self.assertRegex(rec["date"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertEqual(antigravity_usage.MISSING_TIME_COUNT, 0)

    def test_skips_zero_usage_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "zero.db")
            zero = _make_gen_data(
                model=None, inp=0, outp=0, cache_read=0,
                thought_split=0, text_split=0, request_id="r-zero", last_step_index="0",
            )
            nonzero = _make_gen_data(
                model="gemini-4-hydrogen", inp=10, outp=5, cache_read=0,
                request_id="r-ok", last_step_index="0",
            )
            con = _create_db(
                db_path,
                steps=[(0, _make_step_metadata(1794600000))],
                gens=[(0, zero), (1, nonzero)],
            )
            con.close()

            records = antigravity_usage.parse(db_path)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["model"], "gemini-4-hydrogen")
            self.assertEqual(records[0]["total"], 15)

    def test_missing_model_falls_back_to_antigravity_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "conv.db")
            con = _create_db(
                db_path,
                steps=[(2, _make_step_metadata(1794600000))],
                gens=[(0, _make_gen_data(model=None, last_step_index="2"))],
            )
            con.close()
            records = antigravity_usage.parse(db_path)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["model"], "antigravity-unknown")

    def test_skips_missing_usage_corrupt_unknown_wire_and_truncated_blobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "bad.db")
            no_usage = _make_gen_data(include_usage=False, request_id="r0", last_step_index="0")
            unknown_wire = bytes([(1 << 3) | 3])  # wire type 3 (start group, unsupported)
            truncated_varint = bytes([(1 << 3) | 0, 0x80])
            truncated_bytes = bytes([(1 << 3) | 2, 0x20, 0x01, 0x02])
            field_zero = bytes([0x00, 0x01])
            valid = _make_gen_data(request_id="r-ok", last_step_index="0")

            con = _create_db(
                db_path,
                steps=[(0, _make_step_metadata(1794600000))],
                gens=[
                    (0, no_usage),
                    (1, unknown_wire),
                    (2, truncated_varint),
                    (3, truncated_bytes),
                    (4, field_zero),
                    (5, valid),
                ],
            )
            con.close()
            records = antigravity_usage.parse(db_path)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["input"], 100)

    def test_deduplicates_by_request_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "dedup.db")
            row1 = _make_gen_data(inp=111, request_id="dup-1", last_step_index="0")
            row2 = _make_gen_data(inp=222, request_id="dup-1", last_step_index="0")
            row3 = _make_gen_data(inp=333, request_id="uniq-2", last_step_index="0")
            con = _create_db(
                db_path,
                steps=[(0, _make_step_metadata(1794600000))],
                gens=[(0, row1), (1, row2), (2, row3)],
            )
            con.close()
            records = antigravity_usage.parse(db_path)
            self.assertEqual([r["input"] for r in records], [111, 333])

    def test_skips_and_counts_missing_step_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "notime.db")
            gens = [
                (0, _make_gen_data(request_id="r1", last_step_index="99")),  # unmatched idx
                (1, _make_gen_data(request_id="r2", last_step_index=None)),  # missing key
                (2, _make_gen_data(request_id="r3", last_step_index="abc")),  # non-int
                (3, _make_gen_data(request_id="r4", last_step_index="0")),  # valid
            ]
            con = _create_db(
                db_path,
                steps=[(0, _make_step_metadata(1794600000))],
                gens=gens,
            )
            con.close()
            records = antigravity_usage.parse(db_path)
            self.assertEqual(len(records), 1)
            self.assertEqual(antigravity_usage.MISSING_TIME_COUNT, 3)

    def test_reads_wal_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "wal.db")
            con = _create_db(
                db_path,
                steps=[(0, _make_step_metadata(1794600000))],
                gens=[(0, _make_gen_data(inp=77, request_id="wal-req", last_step_index="0"))],
                wal=True,
            )
            try:
                # Keep writer connection open with active WAL/-shm files
                records = antigravity_usage.parse(db_path)
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0]["input"], 77)
            finally:
                con.close()

    def test_discover_does_not_open_files_and_skips_summaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "a.db"), "wb").close()
            open(os.path.join(tmp, "b.db-wal"), "wb").close()
            open(os.path.join(tmp, "conversation_summaries.db"), "wb").close()
            open(os.path.join(tmp, "notes.txt"), "wb").close()

            with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": tmp}):
                with mock.patch("builtins.open", side_effect=AssertionError("open called")), \
                     mock.patch("sqlite3.connect", side_effect=AssertionError("connect called")):
                    found = antigravity_usage.discover()

            self.assertEqual(found, [os.path.join(tmp, "a.db")])

    def test_discover_scans_app_and_cli_roots_and_deduplicates_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "app")
            cli_dir = os.path.join(tmp, "cli")
            os.makedirs(app_dir)
            os.makedirs(cli_dir)
            app_db = os.path.join(app_dir, "a.db")
            cli_db = os.path.join(cli_dir, "b.db")
            open(app_db, "wb").close()
            open(cli_db, "wb").close()
            open(os.path.join(cli_dir, "conversation_summaries.db"), "wb").close()

            with mock.patch.object(antigravity_usage, "ROOT", app_dir), \
                    mock.patch.object(antigravity_usage, "CLI_ROOT", cli_dir), \
                    mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ""}):
                self.assertEqual([app_db, cli_db], antigravity_usage.discover())

            # When CLI_ROOT symlinks to ROOT (or identical files), discover deduplicates.
            link_dir = os.path.join(tmp, "cli-link")
            try:
                os.symlink(app_dir, link_dir, target_is_directory=True)
            except (OSError, NotImplementedError):
                link_dir = app_dir
            with mock.patch.object(antigravity_usage, "ROOT", app_dir), \
                    mock.patch.object(antigravity_usage, "CLI_ROOT", link_dir), \
                    mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ""}):
                self.assertEqual([app_db], antigravity_usage.discover())

            # Explicit TOKENS_ANTIGRAVITY_DIR scans ONLY the override directory.
            override_dir = os.path.join(tmp, "override")
            os.makedirs(override_dir)
            override_db = os.path.join(override_dir, "c.db")
            open(override_db, "wb").close()
            with mock.patch.object(antigravity_usage, "ROOT", app_dir), \
                    mock.patch.object(antigravity_usage, "CLI_ROOT", cli_dir), \
                    mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": override_dir}):
                self.assertEqual([override_db], antigravity_usage.discover())

    def test_duplicate_data_across_app_and_cli_roots_is_counted_once(self):
        from tokens_cli import readers
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "app")
            cli_dir = os.path.join(tmp, "cli")
            os.makedirs(app_dir)
            os.makedirs(cli_dir)

            # Real synthetic DB with 1 turn (total = 100 + 40 + 60 = 200).
            app_db = os.path.join(app_dir, "conv-1.db")
            con = _create_db(
                app_db,
                steps=[(0, _make_step_metadata(1794600000))],
                gens=[(0, _make_gen_data(
                    inp=100, outp=40, cache_read=60,
                    model="gemini-3-pro", request_id="req-1",
                    cascade_id="conv-1", last_step_index="0",
                ))],
            )
            con.close()

            # (1) Hardlink with a different filename in CLI_ROOT -> counted once.
            hard_db = os.path.join(cli_dir, "conv-1-hardlink.db")
            try:
                os.link(app_db, hard_db)
            except OSError:
                hard_db = None
            if hard_db is not None:
                with mock.patch.object(antigravity_usage, "ROOT", app_dir), \
                        mock.patch.object(antigravity_usage, "CLI_ROOT", cli_dir), \
                        mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ""}):
                    self.assertEqual([app_db], antigravity_usage.discover())
                    recs = readers.read_all(sources=["antigravity"], use_cache=False)
                self.assertEqual(1, len(recs))
                self.assertEqual(200, sum(r["total"] for r in recs))
                os.remove(hard_db)

            # (2) Separate copied file with the same conversation filename -> counted once.
            copied_db = os.path.join(cli_dir, "conv-1.db")
            with open(app_db, "rb") as src, open(copied_db, "wb") as dst:
                dst.write(src.read())
            st = os.stat(app_db)
            os.utime(copied_db, ns=(st.st_atime_ns, st.st_mtime_ns))
            with mock.patch.object(antigravity_usage, "ROOT", app_dir), \
                    mock.patch.object(antigravity_usage, "CLI_ROOT", cli_dir), \
                    mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ""}):
                self.assertEqual([app_db], antigravity_usage.discover())
                recs = readers.read_all(sources=["antigravity"], use_cache=False)
            self.assertEqual(1, len(recs))
            self.assertEqual(200, sum(r["total"] for r in recs))

            # (3) When CLI copy is newer (with an extra turn), keep the fresher copy once.
            os.remove(copied_db)
            con2 = _create_db(
                copied_db,
                steps=[(0, _make_step_metadata(1794600000)),
                       (1, _make_step_metadata(1794600060))],
                gens=[(0, _make_gen_data(
                          inp=100, outp=40, cache_read=60,
                          model="gemini-3-pro", request_id="req-1",
                          cascade_id="conv-1", last_step_index="0")),
                      (1, _make_gen_data(
                          inp=50, outp=25, cache_read=0,
                          model="gemini-3-pro", request_id="req-2",
                          cascade_id="conv-1", last_step_index="1"))],
            )
            con2.close()
            os.utime(copied_db, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
            with mock.patch.object(antigravity_usage, "ROOT", app_dir), \
                    mock.patch.object(antigravity_usage, "CLI_ROOT", cli_dir), \
                    mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ""}):
                self.assertEqual([copied_db], antigravity_usage.discover())
                recs = readers.read_all(sources=["antigravity"], use_cache=False)
            self.assertEqual(2, len(recs))
            self.assertEqual(275, sum(r["total"] for r in recs))

    def test_sql_queries_never_reference_forbidden_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "sqlcheck.db")
            con = _create_db(
                db_path,
                steps=[(0, _make_step_metadata(1794600000))],
                gens=[(0, _make_gen_data())],
            )
            con.close()

            executed_sql: list[str] = []
            real_connect = sqlite3.connect

            def spy_connect(*args, **kwargs):
                real_con = real_connect(*args, **kwargs)

                class SpyCon:
                    def execute(self, sql, *a, **kw):
                        executed_sql.append(sql)
                        return real_con.execute(sql, *a, **kw)

                    def close(self):
                        return real_con.close()

                return SpyCon()

            with mock.patch("tokens_cli.antigravity_usage.sqlite3.connect", side_effect=spy_connect):
                records = antigravity_usage.parse(db_path)

            self.assertEqual(len(records), 1)
            self.assertTrue(executed_sql)
            joined = " ".join(executed_sql).lower()
            # step_payload is read only for tool file links (tokens #51); the
            # rendered/conversation-only columns stay unread.
            for forbidden in ("render_info", "task_details", "select *"):
                self.assertNotIn(forbidden, joined)

    def test_cache_roundtrip_and_wal_invalidation(self):
        from tokens_cli import config, live_dashboard, readers

        with tempfile.TemporaryDirectory() as tmp:
            ag_dir = os.path.join(tmp, "ag")
            cache_dir = os.path.join(tmp, "cache")
            os.makedirs(ag_dir, exist_ok=True)
            os.makedirs(cache_dir, exist_ok=True)
            db_path = os.path.join(ag_dir, "conv.db")
            con = _create_db(
                db_path,
                steps=[(0, _make_step_metadata(1794600000))],
                gens=[(0, _make_gen_data(inp=50, outp=10, cache_read=40, request_id="r1", last_step_index="0"))],
                wal=True,
            )

            try:
                # A named zone keeps the disk cache enabled: an unnamed local
                # zone (Windows, some CI runners) intentionally disables reuse.
                with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ag_dir}), \
                     mock.patch.object(config, "CACHE_DIR", cache_dir), \
                     mock.patch.object(config, "CACHE_FILE", os.path.join(cache_dir, "records.json")), \
                     mock.patch.object(config, "TZ", ZoneInfo("UTC")):
                    first = readers.read_all(sources=["antigravity"], use_cache=True)
                    self.assertEqual(len(first), 1)
                    self.assertIsNone(first[0]["cwd"])
                    self.assertTrue(readers._cached_records_valid(first, "antigravity"))

                    # Second call must hit cache without calling antigravity_usage.parse
                    with mock.patch("tokens_cli.antigravity_usage.parse", side_effect=AssertionError("cache miss")):
                        second = readers.read_all(sources=["antigravity"], use_cache=True)
                    self.assertEqual(second, first)

                    poller = live_dashboard.LiveDashboard(["antigravity"], use_cache=False)
                    sig_before = poller._file_signature()

                    # Append a new record via WAL
                    new_data = _make_gen_data(inp=80, outp=20, cache_read=0, request_id="r2", last_step_index="0")
                    con.execute(
                        "INSERT INTO gen_metadata (idx, data, size) VALUES (?, ?, ?)",
                        (1, new_data, len(new_data)),
                    )
                    con.commit()
                    sig_after = poller._file_signature()
                    self.assertNotEqual(sig_before, sig_after)

                    third = readers.read_all(sources=["antigravity"], use_cache=True)
                    self.assertEqual(len(third), 2)
            finally:
                con.close()


if __name__ == "__main__":
    unittest.main()


class AntigravityCwdTests(unittest.TestCase):
    """tokens #51/#56: attribute a conversation to one repo or project."""

    def setUp(self):
        self._orig_missing = antigravity_usage.MISSING_TIME_COUNT
        antigravity_usage.MISSING_TIME_COUNT = 0
        self._roots_env = mock.patch.dict(
            os.environ, {"TOKENS_PROJECT_ROOTS": ""})
        self._roots_env.start()
        self.addCleanup(self._roots_env.stop)

    def tearDown(self):
        antigravity_usage.MISSING_TIME_COUNT = self._orig_missing

    def _repo(self, base: str, name: str = "proj", worktree: bool = False) -> str:
        root = os.path.join(base, name)
        os.makedirs(root)
        if worktree:
            # linked worktrees have a .git file, not a directory
            with open(os.path.join(root, ".git"), "w", encoding="utf-8") as fh:
                fh.write("gitdir: /elsewhere/.git/worktrees/linked\n")
        else:
            os.makedirs(os.path.join(root, ".git"))
        return root

    def _file(self, root: str, *parts: str) -> str:
        path = os.path.join(root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x\n")
        return path

    def _db(self, directory: str, steps, payloads=None, name: str = "conv.db",
            request_id: str = "r1", last_step_index: str = "0") -> str:
        path = os.path.join(directory, name)
        con = _create_db(
            path,
            steps=steps,
            gens=[(0, _make_gen_data(request_id=request_id,
                                     last_step_index=last_step_index))],
            payloads=payloads,
        )
        con.close()
        return path

    def test_single_repository_tool_path_sets_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            target = self._file(repo, "src", "app.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": target})),
            ])
            records = antigravity_usage.parse(db)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["cwd"], os.path.realpath(repo))

    def test_multiple_repositories_leave_cwd_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = self._repo(tmp, "repo-a")
            second = self._repo(tmp, "repo-b")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file",
                    {"Path": self._file(first, "a.py")})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(second, "b.py")})),
            ])
            records = antigravity_usage.parse(db)
            self.assertEqual(len(records), 1)
            self.assertIsNone(records[0]["cwd"])

    def test_placeholder_and_missing_paths_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            placeholder = "file:///absolute/path/to/file#L123-L145"
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file",
                    {"Path": placeholder, "Content": "/definitely/not/here.py"})),
            ])
            records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

            repo = self._repo(tmp)
            target = self._file(repo, "real.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file",
                    {"Path": target, "Note": placeholder})),
            ], name="conv2.db", request_id="r2")
            records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(repo))

    def test_url_encoded_chinese_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            target = self._file(repo, "代码", "文件.py")
            url = Path(target).as_uri()  # file:///C:/... on Windows
            self.assertIn("%E4%BB%A3%E7%A0%81", url)

            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": url})),
            ])
            records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(repo))

            # The same URL in the executed-tool file link (no tool arguments).
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000)),
            ], payloads={0: _make_file_link_payload(url)},
               name="conv2.db", request_id="r2")
            records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(repo))

    def test_path_with_spaces_is_kept_whole(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            target = self._file(repo, "My Project", "app.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": target})),
            ])
            records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(repo))

    def test_worktree_git_file_counts_as_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            main = self._repo(tmp, "tokens")
            worktree = os.path.join(tmp, "tokens-gm-x")
            os.makedirs(worktree)
            with open(os.path.join(worktree, ".git"), "w", encoding="utf-8") as fh:
                fh.write("gitdir: %s\n" % os.path.join(
                    main, ".git", "worktrees", "tokens-gm-x"))
            target = self._file(worktree, "src", "mod.py")
            # A path in the main worktree plus one in the linked worktree is
            # still one repository.
            main_target = self._file(main, "README.md")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file", {"Path": target})),
                (1, _make_step_metadata(
                    1794600060, "read_file", {"Path": main_target})),
            ])
            records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(main))

    def test_file_content_is_not_path_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            mentioned = self._file(repo, "mentioned.py")
            # write_file: Path points outside any repo, Content merely mentions
            # a repo path; only the operated path counts as evidence.
            outside = os.path.join(tmp, "scratch")
            os.makedirs(outside)
            target = os.path.join(outside, "note.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000, "write_file", {
                    "Path": target,
                    "Content": f"# see {mentioned}\n",
                })),
            ])
            records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_message_prose_is_not_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            target = self._file(repo, "secret.py")
            db = self._db(tmp, [
                (0, _make_text_metadata(1794600000, f"see {target} for details")),
            ])
            records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def _project(self, base: str, *parts: str) -> str:
        path = os.path.join(base, *parts)
        os.makedirs(path, exist_ok=True)
        return path

    def test_command_cwd_in_repository_sets_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            workdir = os.path.join(repo, "src")
            os.makedirs(workdir)
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command",
                    {"CommandLine": "npm test", "Cwd": workdir})),
            ])
            records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(repo))

    def test_command_cwd_in_project_child_sets_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "router")
            workdir = self._project(project, "src")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command", {"Cwd": workdir})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(project))

    def test_cwd_from_execution_payload_counts_as_same_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000)),
            ], payloads={0: _make_arg_payload({"Cwd": repo})})
            records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(repo))

    def test_conflicting_cwd_and_file_evidence_leave_cwd_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = self._repo(tmp, "repo-a")
            second = self._repo(tmp, "repo-b")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command", {"Cwd": first})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(second, "b.py")})),
            ])
            records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_multiple_different_cwds_leave_cwd_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = self._repo(tmp, "repo-a")
            second = self._repo(tmp, "repo-b")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command", {"Cwd": first})),
                (1, _make_step_metadata(
                    1794600060, "run_command", {"Cwd": second})),
            ])
            records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_repeated_same_cwd_still_attributes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command", {"Cwd": repo})),
                (1, _make_step_metadata(
                    1794600060, "run_command", {"Cwd": repo})),
            ])
            records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(repo))

    def test_antigravity_data_directory_is_not_project_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "router")
            # Inside the project root, like $HOME/.gemini beside a $HOME root:
            # without the ignore rule this would become the ".gemini" project.
            agdata = self._project(root, ".gemini")
            brain = self._project(agdata, "brain", "conv")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command", {"Cwd": brain})),
                (1, _make_step_metadata(
                    1794600060, "run_command", {"Cwd": project})),
            ])
            with mock.patch.dict(os.environ, {
                "TOKENS_PROJECT_ROOTS": root,
                "TOKENS_ANTIGRAVITY_DIR": agdata,
            }):
                records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(project))

    def test_only_antigravity_data_directory_leaves_cwd_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            self._project(root, "router")
            agdata = self._project(root, ".gemini")
            brain = self._project(agdata, "brain", "conv")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command", {"Cwd": brain})),
            ])
            with mock.patch.dict(os.environ, {
                "TOKENS_PROJECT_ROOTS": root,
                "TOKENS_ANTIGRAVITY_DIR": agdata,
            }):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_root_level_file_is_not_a_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "router")
            notes = self._file(root, "README.md")
            app = self._file(project, "app.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file", {"Path": notes})),
                (1, _make_step_metadata(
                    1794600060, "read_file", {"Path": app})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(project))

    def test_only_root_level_file_leaves_cwd_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            self._project(root, "router")
            notes = self._file(root, "README.md")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file", {"Path": notes})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_cwd_project_conflicts_with_file_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "router")
            repo = self._repo(tmp, "outside-repo")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command", {"Cwd": project})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(repo, "app.py")})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_repository_outside_root_does_not_borrow_in_root_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            inside = self._repo(root, "router")
            outside = self._repo(tmp, "outside-repo")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file",
                    {"Path": self._file(inside, "a.py")})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(outside, "b.py")})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_two_repositories_and_non_git_project_leave_cwd_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            repo_a = self._repo(root, "repo-a")
            repo_b = self._repo(tmp, "outside-repo")
            project_p = self._project(root, "notes")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file",
                    {"Path": self._file(repo_a, "a.py")})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(repo_b, "b.py")})),
                (2, _make_step_metadata(
                    1794600120, "read_file",
                    {"Path": self._file(project_p, "note.md")})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_non_git_parent_cwd_allows_nested_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project_p = self._project(root, "workspace")
            repo_a = self._repo(project_p, "repo-a")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command", {"Cwd": project_p})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(repo_a, "app.py")})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(repo_a))

    def test_in_root_repository_conflicts_with_sibling_non_git_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            repo_x = self._repo(root, "proj-x")
            project_y = self._project(root, "proj-y")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file",
                    {"Path": self._file(repo_x, "app.py")})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(project_y, "note.md")})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_nested_repository_conflicts_when_other_non_git_project_also_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project_p = self._project(root, "workspace")
            repo_a = self._repo(project_p, "repo-a")
            project_y = self._project(root, "other")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command", {"Cwd": project_p})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(repo_a, "app.py")})),
                (2, _make_step_metadata(
                    1794600120, "read_file",
                    {"Path": self._file(project_y, "note.md")})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_two_nested_repositories_under_same_project_leave_cwd_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project_p = self._project(root, "workspace")
            repo_a = self._repo(project_p, "repo-a")
            repo_b = self._repo(project_p, "repo-b")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "run_command", {"Cwd": project_p})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(repo_a, "a.py")})),
                (2, _make_step_metadata(
                    1794600120, "read_file",
                    {"Path": self._file(repo_b, "b.py")})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_worktree_sibling_project_does_not_conflict_with_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            main = self._repo(root, "tokens")
            worktree = os.path.join(root, "tokens-gm-x")
            os.makedirs(worktree)
            with open(os.path.join(worktree, ".git"), "w", encoding="utf-8") as fh:
                fh.write("gitdir: %s\n" % os.path.join(
                    main, ".git", "worktrees", "tokens-gm-x"))
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file",
                    {"Path": self._file(main, "a.py")})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(worktree, "b.py")})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(main))

    def test_project_root_attributes_single_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "router")
            target = self._file(project, "src", "app.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": target})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(project))

    def test_project_root_multiple_children_leave_cwd_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            first = self._project(root, "router")
            second = self._project(root, "tokens")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file",
                    {"Path": self._file(first, "a.py")})),
                (1, _make_step_metadata(
                    1794600060, "read_file",
                    {"Path": self._file(second, "b.py")})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_path_outside_project_roots_leaves_cwd_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            self._project(root, "router")
            outside = self._file(tmp, "scratch", "note.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": outside})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_outside_root_paths_are_ignored_beside_in_root_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "router")
            inside = self._file(project, "app.py")
            scratch = self._file(tmp, "scratch", "note.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(
                    1794600000, "read_file", {"Path": inside})),
                (1, _make_step_metadata(
                    1794600060, "read_file", {"Path": scratch})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(project))

    def test_nested_roots_use_the_most_specific_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "proj")
            sub = self._project(project, "sub")
            target = self._file(sub, "app.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": target})),
            ])
            nested = os.pathsep.join([root, project])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": nested}):
                records = antigravity_usage.parse(db)
            # /code/proj is a root itself, so the project is /code/proj/sub.
            self.assertEqual(records[0]["cwd"], os.path.realpath(sub))

    def test_file_directly_under_root_is_not_a_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            target = self._file(root, "note.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": target})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_git_rule_wins_over_project_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "router")
            repo = self._repo(project, "inner-repo")
            target = self._file(repo, "app.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": target})),
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": root}):
                records = antigravity_usage.parse(db)
            self.assertEqual(records[0]["cwd"], os.path.realpath(repo))

    def test_invalid_project_roots_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "router")
            target = self._file(project, "app.py")
            db = self._db(tmp, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": target})),
            ])
            invalid = os.pathsep.join([
                "relative/dir", os.path.join(tmp, "missing"), "",
            ])
            with mock.patch.dict(os.environ, {"TOKENS_PROJECT_ROOTS": invalid}):
                records = antigravity_usage.parse(db)
            self.assertIsNone(records[0]["cwd"])

    def test_project_roots_change_invalidates_cache(self):
        from tokens_cli import config, readers

        with tempfile.TemporaryDirectory() as tmp:
            ag_dir = os.path.join(tmp, "ag")
            cache_dir = os.path.join(tmp, "cache")
            os.makedirs(ag_dir, exist_ok=True)
            os.makedirs(cache_dir, exist_ok=True)
            first_root = self._project(tmp, "first")
            project = self._project(first_root, "proj")
            target = self._file(project, "app.py")
            second_root = self._project(tmp, "second")
            self._db(ag_dir, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": target})),
            ])

            with mock.patch.dict(os.environ, {
                    "TOKENS_ANTIGRAVITY_DIR": ag_dir,
                    "TOKENS_PROJECT_ROOTS": first_root,
                 }), \
                 mock.patch.object(config, "CACHE_DIR", cache_dir), \
                 mock.patch.object(config, "CACHE_FILE",
                                   os.path.join(cache_dir, "records.json")), \
                 mock.patch.object(config, "TZ", ZoneInfo("UTC")):
                first = readers.read_all(sources=["antigravity"], use_cache=True)
                self.assertEqual(first[0]["cwd"], os.path.realpath(project))

                os.environ["TOKENS_PROJECT_ROOTS"] = second_root
                with mock.patch(
                    "tokens_cli.antigravity_usage.parse_state",
                    wraps=antigravity_usage.parse_state,
                ) as parse_spy:
                    second = readers.read_all(
                        sources=["antigravity"], use_cache=True)
                self.assertGreaterEqual(parse_spy.call_count, 1)
                self.assertIsNone(second[0]["cwd"])

    def test_dashboard_project_lens_groups_by_project_cwd(self):
        from tokens_cli import dashboard_payload

        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "lens-project")
            record = {
                "source": "antigravity",
                "ts": "2026-07-01T10:00:00Z",
                "date": "2026-07-01",
                "model": "gemini-4-hydrogen",
                "input": 10,
                "output": 5,
                "cache_read": 0,
                "cache_write": 0,
                "total": 15,
                "session": "cas-1",
                "cwd": os.path.realpath(project),
            }
            payload = dashboard_payload.build_payload(
                [record], sources=["antigravity"])
            idents = {item[2] for item in payload["top_cwds"]}
            self.assertIn(os.path.realpath(project), idents)
            labels = {item[0] for item in payload["top_cwds"]}
            self.assertTrue(any("lens-project" in label for label in labels))

    def test_anonymized_report_hides_project_root_cwd(self):
        from tokens_cli import dashboard_payload

        with tempfile.TemporaryDirectory() as tmp:
            root = self._project(tmp, "code")
            project = self._project(root, "secret-project")
            record = {
                "source": "antigravity",
                "ts": "2026-07-01T10:00:00Z",
                "date": "2026-07-01",
                "model": "gemini-4-hydrogen",
                "input": 10,
                "output": 5,
                "cache_read": 0,
                "cache_write": 0,
                "total": 15,
                "session": "cas-secret-session",
                "cwd": os.path.realpath(project),
            }
            payload = dashboard_payload.build_payload(
                [record], sources=["antigravity"], anonymize=True)
            serialized = json.dumps(payload, ensure_ascii=False)
            for sensitive in (os.path.realpath(project), "secret-project",
                              "cas-secret-session"):
                self.assertNotIn(sensitive, serialized)
            project_ids = {item[2] for item in payload["top_cwds"]}
            self.assertTrue(project_ids)
            self.assertTrue(all(pid.startswith("Project-") for pid in project_ids))

    def test_cache_version_upgrade_reparses_and_keeps_cwd(self):
        from tokens_cli import config, readers

        with tempfile.TemporaryDirectory() as tmp:
            ag_dir = os.path.join(tmp, "ag")
            cache_dir = os.path.join(tmp, "cache")
            os.makedirs(ag_dir, exist_ok=True)
            os.makedirs(cache_dir, exist_ok=True)
            repo = self._repo(tmp)
            target = self._file(repo, "src", "app.py")
            self._db(ag_dir, [
                (0, _make_step_metadata(1794600000, "read_file", {"Path": target})),
            ])

            with mock.patch.dict(os.environ, {"TOKENS_ANTIGRAVITY_DIR": ag_dir}), \
                 mock.patch.object(config, "CACHE_DIR", cache_dir), \
                 mock.patch.object(config, "CACHE_FILE",
                                   os.path.join(cache_dir, "records.json")), \
                 mock.patch.object(config, "TZ", ZoneInfo("UTC")):
                first = readers.read_all(sources=["antigravity"], use_cache=True)
                self.assertEqual(first[0]["cwd"], os.path.realpath(repo))

                with open(config.CACHE_FILE, encoding="utf-8") as fh:
                    cache = json.load(fh)
                cache["_v"] = readers.CACHE_VERSION - 1
                with open(config.CACHE_FILE, "w", encoding="utf-8") as fh:
                    json.dump(cache, fh)

                with mock.patch(
                    "tokens_cli.antigravity_usage.parse_state",
                    wraps=antigravity_usage.parse_state,
                ) as parse_spy:
                    second = readers.read_all(
                        sources=["antigravity"], use_cache=True)
                self.assertGreaterEqual(parse_spy.call_count, 1)
                self.assertEqual(second, first)
                self.assertEqual(second[0]["cwd"], os.path.realpath(repo))

    def test_anonymized_report_hides_antigravity_cwd(self):
        from tokens_cli import dashboard_payload

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, "secret-repo")
            record = {
                "source": "antigravity",
                "ts": "2026-07-01T10:00:00Z",
                "date": "2026-07-01",
                "model": "gemini-4-hydrogen",
                "input": 10,
                "output": 5,
                "cache_read": 0,
                "cache_write": 0,
                "total": 15,
                "session": "cas-secret-session",
                "cwd": os.path.realpath(repo),
            }
            payload = dashboard_payload.build_payload(
                [record], sources=["antigravity"], anonymize=True)
            serialized = json.dumps(payload, ensure_ascii=False)
            self.assertTrue(payload["anonymized"])
            for sensitive in (os.path.realpath(repo), "secret-repo",
                              "cas-secret-session"):
                self.assertNotIn(sensitive, serialized)
            project_ids = {item[2] for item in payload["top_cwds"]}
            self.assertTrue(project_ids)
            self.assertTrue(all(pid.startswith("Project-") for pid in project_ids))

    def test_blobopen_matches_inmemory_path_for_large_blobs_and_corrupt_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, "blob-repo")
            target = os.path.join(repo, "app.py")
            with open(target, "w", encoding="utf-8") as fh:
                fh.write("# synthetic\n")
            # Build a large (>20 KB) step_payload with non-140 filler, 140.2.7
            # ignored output artifact, and 140.2.3.9.2.1 file link.
            link = _pb_str(1, f"{Path(target).as_uri()}#L1-L5")
            view = _pb_bytes(9, _pb_bytes(2, link))
            big_artifact = _pb_bytes(7, b"ignored-output-" * 1500)
            f140 = _pb_bytes(140, _pb_bytes(2, big_artifact + _pb_bytes(3, view)))
            big_payload = _pb_bytes(19, b"prose-" * 1500) + f140

            # Build a large (>20 KB) gen_metadata.data with huge field 1.2 filler.
            usage = _pb_varint(2, 123) + _pb_varint(3, 45) + _pb_varint(5, 678)
            inner = (
                _pb_bytes(2, b"prompt-context-" * 1500)
                + _pb_bytes(4, usage)
                + _pb_str(19, "gemini-4-hydrogen")
                + _pb_bytes(20, _pb_str(1, "request_id") + _pb_str(2, "req-big"))
                + _pb_bytes(20, _pb_str(1, "cascade_id") + _pb_str(2, "cas-big"))
                + _pb_bytes(20, _pb_str(1, "last_step_index") + _pb_str(2, "0"))
            )
            big_gen = _pb_bytes(1, inner)
            corrupt_big_gen = _pb_bytes(1, _pb_bytes(2, b"x" * 20000) + bytes([(4 << 3) | 3]))

            db_path = os.path.join(tmp, "big.db")
            con = _create_db(
                db_path,
                steps=[(0, _make_step_metadata(1794600000))],
                gens=[(0, big_gen), (1, corrupt_big_gen)],
                payloads={0: big_payload},
            )
            con.execute("INSERT INTO gen_metadata (idx, data, size) VALUES (2, NULL, 0)")
            con.execute("INSERT INTO gen_metadata (idx, data, size) VALUES (3, 42, 1)")
            con.commit()
            con.close()

            fast_recs, fast_partial = antigravity_usage.parse_state(db_path)
            with mock.patch.object(antigravity_usage, "_BLOBOPEN_THRESHOLD", 10 ** 9):
                slow_recs, slow_partial = antigravity_usage.parse_state(db_path)
            self.assertEqual(slow_recs, fast_recs)
            self.assertEqual(slow_partial, fast_partial)
            self.assertEqual(1, len(fast_recs))
            self.assertEqual(3, fast_partial)
            self.assertEqual(os.path.realpath(repo), fast_recs[0]["cwd"])
            self.assertEqual(123 + 45 + 678, fast_recs[0]["total"])

    def test_early_conflict_short_circuit_preserves_timestamps_and_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_a = self._repo(tmp, "repo-a")
            repo_b = self._repo(tmp, "repo-b")
            file_a = os.path.join(repo_a, "a.py")
            file_b = os.path.join(repo_b, "b.py")
            for p in (file_a, file_b):
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write("x\n")
            db_path = os.path.join(tmp, "conflict.db")
            con = _create_db(
                db_path,
                steps=[
                    (0, _make_step_metadata(1794600000, "read_file", {"Path": file_a})),
                    (1, _make_step_metadata(1794600060, "read_file", {"Path": file_b})),
                    (2, _make_step_metadata(1794600120)),
                    (3, bytes([(1 << 3) | 3])),  # corrupt metadata after conflict
                ],
                gens=[
                    (0, _make_gen_data(inp=50, outp=25, cache_read=0,
                                       request_id="req-after-conflict",
                                       last_step_index="2")),
                ],
            )
            con.close()
            recs, partial = antigravity_usage.parse_state(db_path)
            self.assertEqual(1, len(recs))
            self.assertIsNone(recs[0]["cwd"])
            self.assertEqual("2026-11-13T20:02:00Z", recs[0]["ts"])
            self.assertEqual(1, partial)

    def test_scan_cache_matches_uncached_and_clears_on_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp, "cached-repo")
            target = os.path.join(repo, "mod.py")
            with open(target, "w", encoding="utf-8") as fh:
                fh.write("x\n")
            paths = []
            for idx in (0, 1):
                db_path = os.path.join(tmp, f"conv-{idx}.db")
                con = _create_db(
                    db_path,
                    steps=[(0, _make_step_metadata(1794600000 + idx * 60, "read_file", {"Path": target}))],
                    gens=[(0, _make_gen_data(request_id=f"r-{idx}", last_step_index="0"))],
                )
                con.close()
                paths.append(db_path)
            uncached = [antigravity_usage.parse_state(p) for p in paths]
            with antigravity_usage.scan_cache():
                self.assertIsNotNone(antigravity_usage._SCAN_CACHE)
                cached = [antigravity_usage.parse_state(p) for p in paths]
            self.assertIsNone(antigravity_usage._SCAN_CACHE)
            self.assertEqual(uncached, cached)
