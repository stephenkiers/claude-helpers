#!/usr/bin/env python3
"""GithubProvider.merged_pr (#1197): pull request numbers and pull requests from another repository."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.provider import GithubProvider  # noqa: E402

h = Harness("Flow v3 GithubProvider.merged_pr")


class Fake(GithubProvider):
    """Answers the one graphql call with `node` as issueOrPullRequest."""

    def __init__(self, node):
        super().__init__("owner/name")
        self.node = node

    def _gh_raw(self, args, timeout):
        doc = {"data": {"repository": {"issueOrPullRequest": self.node}}}
        return subprocess.CompletedProcess(args, 0, json.dumps(doc).encode(), b"")


def pull(merged, oid):
    return {"__typename": "PullRequest", "merged": merged, "mergeCommit": {"oid": oid} if oid else None}


def ref(number, oid, repository):
    return {"number": number, "merged": True, "baseRefName": "main", "mergeCommit": {"oid": oid},
            "repository": {"nameWithOwner": repository}}


def issue(*nodes):
    return {"__typename": "Issue", "closedByPullRequestsReferences": {"nodes": list(nodes)}}


h.test_result("a merged pull request number gives its own merge commit",
              Fake(pull(True, "aaa")).merged_pr(7) == "aaa")
h.test_result("a closed, unmerged pull request number gives None", Fake(pull(False, None)).merged_pr(7) is None)
got = Fake(issue(ref(3, "mine", "Owner/Name"), ref(900, "theirs", "other/repo"))).merged_pr(7)
h.test_result("a higher-numbered pull request from another repository is ignored", got == "mine", repr(got))
h.test_result("only another repository's pull request gives None",
              Fake(issue(ref(900, "theirs", "other/repo"))).merged_pr(7) is None)

h.summarize_and_exit()
