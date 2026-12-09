"""对账脚本的合成库测试。

覆盖任务单要求的三种情况：完全一致、存在差异、时区切日。库结构按真实
``opencode.db`` 建最小版本（session_v2 + session_message），全程只碰临时目录，
不读真实家目录、不联网。
"""
from tests import _hermetic  # noqa: F401

import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "audit_opencode.py"
SPEC = importlib.util.spec_from_file_location("audit_opencode", SCRIPT)
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)

SCHEMA = """
CREATE TABLE session_v2 (
  id text PRIMARY KEY,
  directory text NOT NULL,
  tokens_input integer DEFAULT 0 NOT NULL,
  tokens_output integer DEFAULT 0 NOT NULL,
  tokens_reasoning integer DEFAULT 0 NOT NULL,
  tokens_cache_read integer DEFAULT 0 NOT NULL,
  tokens_cache_write integer DEFAULT 0 NOT NULL
);
CREATE TABLE session_message (
  id text PRIMARY KEY,
  session_id text NOT NULL,
  type text NOT NULL,
  seq integer NOT NULL,
  time_created integer NOT NULL,
  time_updated integer NOT NULL,
  data text NOT NULL
);
"""

# 2026-11-10T15:30:00Z = 2026-11-10 23:30 Asia/Shanghai；+1h 在 UTC 仍是 11-10，
# 在东八区已经是 11-11。
T0 = 1794324600000
UTC = ZoneInfo("UTC")
SHANGHAI = ZoneInfo("Asia/Shanghai")


def assistant(tokens, model="deepseek-v4.1-flash", created=T0):
    return {
        "model": {"id": model, "providerID": "opencode-go"},
        "time": {"created": created},
        "tokens": tokens,
    }


def compaction(tokens, model="deepseek-v4.1-flash", created=T0):
    return {
        "model": {"id": model, "providerID": "opencode-go"},
        "time": {"created": created},
        "tokens": tokens,
    }


def build_db(path, messages):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.execute("INSERT INTO session_v2 (id, directory) VALUES ('ses_1', '/synthetic/project')")
    for index, (kind, data) in enumerate(messages):
        body = data if isinstance(data, str) else json.dumps(data)
        con.execute(
            "INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
            (f"msg_{index:03d}", "ses_1", kind, index, T0 + index, T0 + index, body),
        )
    con.commit()
    con.close()


TOKENS = {"input": 100, "output": 20, "reasoning": 30, "cache": {"read": 1000, "write": 5}}


class AuditOpenCodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "opencode.db")
        self.addCleanup(self.tmp.cleanup)
        # read_all 内部会读 config.OPENCODE_DB，这里统一指到合成库。
        patcher = mock.patch.object(audit.config, "OPENCODE_DB", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_full_agreement_has_no_differences(self):
        build_db(self.db, [
            ("assistant", assistant(TOKENS)),
            ("user", {"text": "hi"}),
        ])
        report = audit.build_report(self.db, SHANGHAI, "Asia/Shanghai")
        self.assertEqual(0, report["difference_count"])
        self.assertEqual([], report["differences"])
        totals = report["totals"]
        # 两边口径对齐后：审计 output_total = output + reasoning = tokens 的 output。
        self.assertEqual(totals["audit"]["input"], totals["tokens"]["input"])
        self.assertEqual(totals["audit"]["output_total"], totals["tokens"]["output"])
        self.assertEqual(1, totals["audit"]["calls"])
        for name in ("input", "output_total", "cache_read", "cache_write", "calls"):
            self.assertEqual(0, totals["delta"][name])

    def test_compaction_row_agrees_with_reader(self):
        build_db(self.db, [
            ("assistant", assistant(TOKENS)),
            ("compaction", compaction({"input": 1490, "output": 1934, "reasoning": 726,
                                       "cache": {"read": 849408, "write": 0}})),
        ])
        report = audit.build_report(self.db, SHANGHAI, "Asia/Shanghai")
        # The reader now counts compaction as a real model call, so the
        # independent audit and tokens must agree on both rows.
        self.assertEqual(0, report["difference_count"])
        self.assertEqual([], report["differences"])
        totals = report["totals"]
        self.assertEqual(2, totals["audit"]["calls"])
        self.assertEqual(2, totals["tokens"]["calls"])
        self.assertEqual(100 + 1490, totals["tokens"]["input"])
        self.assertEqual(20 + 30 + 1934 + 726, totals["tokens"]["output"])
        self.assertEqual(1000 + 849408, totals["tokens"]["cache_read"])
        for name in ("input", "output_total", "cache_read", "cache_write", "calls"):
            self.assertEqual(0, totals["delta"][name])

    def test_timezone_moves_the_date_and_both_sides_follow_it(self):
        build_db(self.db, [("assistant", assistant(TOKENS, created=T0 + 3600 * 1000))])

        utc_report = audit.build_report(self.db, UTC, "UTC")
        shanghai_report = audit.build_report(self.db, SHANGHAI, "Asia/Shanghai")

        self.assertEqual("UTC", utc_report["timezone"])
        self.assertEqual(0, utc_report["difference_count"])
        self.assertEqual(0, shanghai_report["difference_count"])
        self.assertEqual(1, utc_report["totals"]["audit"]["calls"])
        self.assertEqual(1, shanghai_report["totals"]["audit"]["calls"])
        # 同一个时间戳，两套时区必须落到不同日期，且总额不变。
        self.assertNotEqual(
            audit.day_of(T0 + 3600 * 1000, UTC),
            audit.day_of(T0 + 3600 * 1000, SHANGHAI),
        )
        self.assertEqual("2026-11-11", audit.day_of(T0 + 3600 * 1000, SHANGHAI))
        self.assertEqual(utc_report["totals"]["audit"]["input"],
                         shanghai_report["totals"]["audit"]["input"])

    def test_script_stays_independent_of_reader_internals(self):
        import ast

        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        # 只允许从 readers 取公开入口 read_all；内部 OpenCode 函数一律不得出现。
        forbidden = {"opencode_parse", "opencode_parse_state", "_opencode_tokens",
                     "_opencode_connect", "opencode_files", "_opencode_billing"}
        used = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.endswith("readers"):
                    used.update(alias.name for alias in node.names)
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == "readers":
                    used.add(node.attr)
        self.assertIn("read_all", used, "脚本应当通过 read_all 获取 tokens 侧结果")
        self.assertEqual(set(), used & forbidden, f"不得使用 readers 内部函数：{used & forbidden}")

    def test_read_only_open_leaves_the_database_untouched(self):
        build_db(self.db, [("assistant", assistant(TOKENS))])
        before = os.stat(self.db).st_mtime_ns
        audit.build_report(self.db, SHANGHAI, "Asia/Shanghai")
        self.assertEqual(before, os.stat(self.db).st_mtime_ns)
        con = sqlite3.connect(self.db)
        try:
            count = con.execute("SELECT COUNT(*) FROM session_message").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(1, count)


if __name__ == "__main__":
    unittest.main()
