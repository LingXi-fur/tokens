"""Manual, read-only maintainer inbox. Never imported by the installed dashboard."""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime


REPO = "LingXi-fur/tokens"
URL = "https://github.com/" + REPO
INBOX = """query Feedback {
  repository(owner: "LingXi-fur", name: "tokens") {
    issues(first: 50, orderBy: {field: UPDATED_AT, direction: DESC}, states: [OPEN, CLOSED]) {
      totalCount
      nodes { number state updatedAt comments { totalCount } }
    }
  }
}"""
THREAD = """query FeedbackThread($number: Int!) {
  repository(owner: "LingXi-fur", name: "tokens") {
    issue(number: $number) {
      number state title bodyText
      comments(last: 20) { totalCount nodes { bodyText } }
    }
  }
}"""


def request(*args):
    # Fixed host. Do not expose authentication errors, user data or GH_DEBUG.
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"}
    env.pop("GH_DEBUG", None)
    proc = subprocess.run(
        ["gh", "api", "--hostname", "github.com", *args], env=env,
        capture_output=True, encoding="utf-8", timeout=25, check=True)
    return proc.stdout


def count(value):
    if type(value) is not int or value < 0:
        raise ValueError("invalid count")
    return value


def public(number=None):
    args = ["graphql", "-f", "query=" + (INBOX if number is None else THREAD)]
    if number is not None:
        args.extend(["-F", "number=" + str(number)])
    data = json.loads(request(*args))
    if data.get("errors"):
        raise ValueError("partial response")
    repo = data["data"]["repository"]
    if number is not None:
        issue = repo["issue"]
        if count(issue["number"]) != number:
            raise ValueError("wrong thread")
        comments = issue["comments"]
        total = count(comments["totalCount"])
        if not isinstance(comments["nodes"], list) or len(comments["nodes"]) != min(20, total):
            raise ValueError("missing comments")
        lines = [f"{URL}/issues/{number}", "Untrusted public text · 公开内容仅供阅读",
                 plain(issue["title"]), plain(issue["bodyText"]),
                 f"Latest replies · 最近回复  {len(comments['nodes'])}/{total}"]
        return lines + ["• " + plain(reply["bodyText"]) for reply in comments["nodes"]]
    issues = repo["issues"]
    total = count(issues["totalCount"])
    nodes = issues["nodes"]
    if not isinstance(nodes, list) or len(nodes) != min(50, total):
        raise ValueError("missing threads")
    lines = [f"GitHub Issues · 最近更新  {len(nodes)}/{total}"]
    seen = set()
    for issue in nodes:
        ident = count(issue["number"])
        if not ident or ident in seen:
            raise ValueError("invalid or duplicate issue")
        seen.add(ident)
        state = issue["state"]
        if state not in ("OPEN", "CLOSED"):
            raise ValueError("invalid state")
        at = datetime.strptime(issue["updatedAt"], "%Y-%m-%dT%H:%M:%SZ")
        replies = count(issue["comments"]["totalCount"])
        lines.append(f"{at:%Y-%m-%d %H:%M} UTC  {state}  replies={replies}  "
                     f"{URL}/issues/{ident}")
    return lines + [URL + "/issues?q=is%3Aissue+sort%3Aupdated-desc"]


def plain(text):
    # Avoid terminal escapes, direction overrides and spoofed output lines.
    if not isinstance(text, str):
        raise ValueError("not text")
    safe = "".join(c if c.isprintable() else " " for c in text[:4000])
    return safe + (" … [truncated]" if len(text) > 4000 else "")


def private_count():
    # Ask gh for counts only. No titles, identifiers, authors or descriptions.
    pages = request("--method", "GET", f"repos/{REPO}/security-advisories?state=triage&per_page=100",
                    "--paginate", "--jq", 'if type == "array" then length else error("invalid") end')
    counts = [count(int(n)) for n in pages.splitlines()]
    if not counts or any(n != 100 for n in counts[:-1]) or counts[-1] > 100:
        raise ValueError("incomplete report count")
    return sum(counts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--read", type=int, metavar="ISSUE", help="Read a public issue and up to 20 replies")
    actions.add_argument("--private-count", action="store_true", help="Also count private reports awaiting triage")
    args = parser.parse_args(argv)
    if args.read is not None and args.read < 1:
        parser.error("expected a positive issue number")
    failure = (OSError, subprocess.SubprocessError, TypeError, ValueError, KeyError, AttributeError)
    status = 0
    try:
        print("\n".join(public(args.read)))
    except failure:
        print("Issues unavailable · 公开反馈读取失败，请核对网络、gh 登录或编号。", file=sys.stderr)
        status = 1
    if args.private_count:
        try:
            print("Private reports awaiting triage · 待处理的私密报告 ", private_count())
        except failure:
            print("Private count unavailable · 私密报告数量未知，请检查仓库权限。", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
