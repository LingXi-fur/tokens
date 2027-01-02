"""Synthetic replies only. The maintainer inbox must never contact GitHub in tests."""
from tests import _hermetic  # noqa: F401

import importlib.util
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "feedback_inbox.py"
SPEC = importlib.util.spec_from_file_location("feedback_inbox", SCRIPT)
inbox = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inbox)


def response(text):
    return subprocess.CompletedProcess([], 0, stdout=text, stderr="")


def repository(**fields):
    return response(json.dumps({"data": {"repository": fields}}))


def listing(*nodes, total=None):
    return repository(issues=dict(totalCount=len(nodes) if total is None else total, nodes=nodes))


def sample(number=7, state="OPEN", replies=1):
    return dict(number=number, state=state, updatedAt="2026-07-02T12:23:45Z",
                comments=dict(totalCount=replies), title="hidden title", bodyText="hidden body")


class FeedbackInboxTests(unittest.TestCase):
    def invoke(self, args, *replies):
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {"GH_DEBUG": "api"}), \
                patch.object(inbox.subprocess, "run", side_effect=replies) as run, \
                redirect_stdout(out), redirect_stderr(err):
            status = inbox.main(args)
        for call in run.call_args_list:
            command = call.args[0]
            self.assertEqual(command[:4], ["gh", "api", "--hostname", "github.com"])
            self.assertNotIn("GH_DEBUG", call.kwargs["env"])
            self.assertTrue(call.kwargs["check"])
            self.assertLessEqual(call.kwargs["timeout"], 30)
            self.assertNotIn("mutation", " ".join(command).lower())
        return status, out.getvalue(), err.getvalue(), [call.args[0] for call in run.call_args_list]

    def test_default_lists_open_and_closed_without_authors_or_text(self):
        status, out, err, calls = self.invoke([], listing(sample(), sample(2, "CLOSED", 10)))
        self.assertEqual((status, err, len(calls)), (0, "", 1))
        self.assertIn("2/2", out)
        self.assertIn("2026-07-02 12:23 UTC  OPEN  replies=1", out)
        self.assertIn("CLOSED  replies=10", out)
        self.assertIn("https://github.com/LingXi-fur/tokens/issues/2", out)
        self.assertNotIn("hidden", out)
        query = " ".join(calls[0])
        self.assertIn("UPDATED_AT", query)
        for term in ("author", "body", "title", "security-advisories"):
            self.assertNotIn(term, query)

    def test_latest_public_thread_only_when_requested_and_treated_as_text(self):
        thread = dict(number=7, title="A\x1b[2J", bodyText="example\n\u202esynthetic",
                      comments=dict(totalCount=22, nodes=[{"bodyText": "reply " + "x" * 4001}] * 20))
        status, out, err, calls = self.invoke(["--read", "7"], repository(issue=thread))
        self.assertEqual((status, err, len(calls)), (0, "", 1))
        self.assertIn("number=7", calls[0])
        self.assertIn("Untrusted", out)
        self.assertIn("example  synthetic", out)
        self.assertIn("20/22", out)
        self.assertEqual(out.count("[truncated]"), 20)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\u202e", out)

    def test_private_count_is_opt_in_and_paginated_by_gh(self):
        status, out, err, calls = self.invoke(["--private-count"], listing(), response("100\n3\n"))
        self.assertEqual((status, err, len(calls)), (0, "", 2))
        self.assertIn("0/0", out)
        self.assertTrue(out.strip().endswith("103"))
        self.assertEqual(calls[1][4:7], ["--method", "GET",
                         "repos/LingXi-fur/tokens/security-advisories?state=triage&per_page=100"])
        self.assertIn("--paginate", calls[1])
        self.assertIn("length", calls[1][calls[1].index("--jq") + 1])

    def test_failure_is_not_empty_and_never_echoes_api_errors(self):
        failed = subprocess.CalledProcessError(1, "gh", stderr="private detail")
        status, out, err, _ = self.invoke(["--private-count"], failed, response("0\n"))
        self.assertEqual(status, 1)
        self.assertNotIn("0/0", out)
        self.assertIn("Issues unavailable", err)
        self.assertTrue(out.strip().endswith("0"))
        self.assertNotIn("private detail", out + err)
        for page in (failed, response(""), response("101"), response("4\n2"), response("private detail")):
            with self.subTest(page=type(page)):
                status, out, err, _ = self.invoke(["--private-count"], listing(), page)
                self.assertEqual(status, 1)
                self.assertIn("0/0", out)
                self.assertNotIn("Private", out)
                self.assertIn("Private count unavailable", err)
                self.assertNotIn("private detail", out + err)

    def test_rejects_partial_or_wrong_responses(self):
        for result in (listing(total=1), listing(sample(), sample()), listing(sample(0)),
                       listing(sample(replies=True)), listing(sample(state="UNKNOWN")),
                       response('{"data":{},"errors":[{"message":"hidden"}]}'), FileNotFoundError()):
            status, out, err, _ = self.invoke([], result)
            self.assertEqual((status, out), (1, ""))
            self.assertNotIn("hidden", err)
        for thread in (None, sample(19), sample()):
            status, out, _, _ = self.invoke(["--read", "7"], repository(issue=thread))
            self.assertEqual((status, out), (1, ""))

    def test_invalid_or_combined_actions_never_query(self):
        for args in (["--read", "0"], ["--read", "1", "--private-count"], ["--read", "invalid"]):
            with self.assertRaises(SystemExit) as raised:
                self.invoke(args)
            self.assertEqual(raised.exception.code, 2)
