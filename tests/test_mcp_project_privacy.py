import copy
import json
import unittest

from tests import _hermetic  # noqa: F401
from tokens_cli import mcp_server


class SanitizeProjectReportPrivacyTests(unittest.TestCase):
    def test_nested_raw_paths_reduced_to_basename_and_dots_unassigned(self):
        report = {
            "window": {"timezone": "UTC"},
            "projects": [
                {"project": "/Users/alice/work/nested/alpha-app/", "top_tool": "claude", "top_model": "sonnet", "sessions": 3},
                {"project": r"C:\Users\bob\code\nested\beta-app\\", "top_tool": "codex", "top_model": "gpt-5", "sessions": 2},
                {"project": "/private/secret/..", "sessions": 1},
                {"project": ".", "sessions": 1},
                {"project": None, "sessions": 1},
            ],
        }
        out = mcp_server._sanitize_project_report(report, anonymize=False)
        rows = out["projects"]
        self.assertEqual(
            [r["project"] for r in rows],
            ["alpha-app", "beta-app", "(unassigned)", "(unassigned)", "(unassigned)"],
        )
        self.assertTrue(all(r["unassigned"] for r in rows[2:]))
        serialized = json.dumps(out)
        for secret in ("Users", "alice", "bob", "nested", "private", "secret"):
            self.assertNotIn(secret, serialized)

    def test_terminal_control_and_bidi_chars_stripped_with_fallbacks(self):
        report = {
            "sources_filter": ["\x1bclaude\x07", "\x00\r\n\u202e", 123],
            "window": {"timezone": "\x1b\u202eUTC\r\n"},
            "projects": [
                {"project": "/srv/hidden/\x1b\x07repo\u202e\n", "top_tool": "\x00codex\x1b", "top_model": "gpt-\u202e5\r\n", "sessions": 2},
                {"project": "/srv/hidden/\x1b\x07\u202e", "top_tool": "\x00\x1b", "top_model": "\r\n\u202e", "sessions": 1},
            ],
        }
        out = mcp_server._sanitize_project_report(report, anonymize=False)
        self.assertEqual(out["sources_filter"], ["claude"])
        self.assertEqual(out["window"]["timezone"], "UTC")
        first, second = out["projects"]
        self.assertEqual((first["project"], first["top_tool"], first["top_model"]), ("repo", "codex", "gpt-5"))
        self.assertEqual((second["project"], second["top_tool"], second["top_model"]), ("(unassigned)", "unknown", "unknown"))
        self.assertTrue(second["unassigned"])
        serialized = json.dumps(out, ensure_ascii=False)
        for bad in ("\x00", "\x07", "\x1b", "\r", "\n", "\u202e", "hidden"):
            self.assertNotIn(bad, serialized)

    def test_anonymize_hides_sources_and_preserves_aliases_and_sessions(self):
        report = {
            "sources_filter": ["claude", "codex"],
            "window": {"timezone": ""},
            "projects": [
                {"project": "project-1", "unassigned": False, "top_tool": "tool-1", "top_model": "model-1", "sessions": 4},
            ],
        }
        anon = mcp_server._sanitize_project_report(report, anonymize=True)
        self.assertTrue(anon["anonymized"])
        self.assertEqual(anon["sources_filter"], [])
        self.assertEqual(anon["window"]["timezone"], "local")
        self.assertEqual(anon["projects"][0]["project"], "project-1")
        self.assertEqual(anon["projects"][0]["sessions"], 4)

        named = mcp_server._sanitize_project_report(report, anonymize=False)
        self.assertFalse(named["anonymized"])
        self.assertEqual(named["sources_filter"], ["claude", "codex"])

    def test_unassigned_sessions_and_input_immutability(self):
        report = {
            "sources_filter": ["claude"],
            "window": None,
            "projects": [
                "not-a-dict",
                {"project": "/home/alice/private/secret-repo", "unassigned": True, "top_tool": "claude", "top_model": "sonnet", "sessions": 7},
            ],
        }
        snapshot = copy.deepcopy(report)
        out = mcp_server._sanitize_project_report(report, anonymize=True)
        self.assertEqual(len(out["projects"]), 1)
        row = out["projects"][0]
        self.assertEqual(row["project"], "(unassigned)")
        self.assertEqual(row["sessions"], 7)
        self.assertNotIn("secret-repo", json.dumps(out))
        self.assertEqual(report, snapshot)


if __name__ == "__main__":
    unittest.main()
