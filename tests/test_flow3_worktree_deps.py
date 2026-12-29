#!/usr/bin/env python3
"""Worktree stage dependency check (#1197): same verdicts as requirement_status, merge evidence, Requires lines."""

import _test_harness  # noqa: F401  (isolates direct runs)

import dataclasses
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, deps, gitops, repoconfig, tickets  # noqa: E402
from scripts.flow3.provider import Issue, Provider, ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402
import subprocess  # noqa: E402


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Reached(Exception):
    """Raised by the stubbed create_worktree: every dependency check passed."""


class FakeProvider(Provider):
    """Explicit get_issue and merged_pr. `merged` maps number -> sha, None, or an exception to raise."""
    name = "fake"

    def __init__(self, body, states, merged):
        self.body, self.states, self.merged = body, states, merged

    def get_issue(self, number):
        if number in self.states:
            return Issue(number, "dep", "Body.", self.states[number], ())
        return Issue(number, "ticket", self.body, "open", ())

    def merged_pr(self, number):
        out = self.merged.get(number)
        if isinstance(out, Exception):
            raise out
        return out

    def blocked_by(self, number):
        return []

    def issue_states(self, numbers):
        return {n: self.states[n] for n in numbers if n in self.states}


def make_ctx():
    origin, clone = TMP / "o.git", TMP / "c"
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    (clone / ".claude" / "flow.yaml").write_text("provider: local\ncheck: {full: 'true'}\n")
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    (origin / "flow3" / "issues").mkdir(parents=True)
    (origin / "flow3" / "issues" / "500.md").write_text("# T\n\n\nBody.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), 500, "T", clone)
    return context.build(flow)


CTX = make_ctx()
EVENTS = []
FLOWS = []


def _fetch(*a, **k):
    EVENTS.append("fetch")


def _reached(*a, **k):
    raise Reached()


def _flow_rows(*a, **k):
    return list(FLOWS)


gitops.fetch = _fetch  # type: ignore[assignment]
gitops.create_worktree = _reached  # type: ignore[assignment]
gitops.is_ancestor = lambda *a, **k: "yes"  # type: ignore[assignment]
tickets.flow_rows = _flow_rows  # type: ignore[assignment]
for _mod in (worktree, getattr(worktree, "merge_evidence", None)):
    if _mod is not None and hasattr(_mod, "flow_rows"):
        _mod.flow_rows = _flow_rows


def verdict(body, states, merged=None, flows=(), strict=True):
    """Run the stage on a fake provider: ('pass', None) or ('stop', FlowStop)."""
    del EVENTS[:]
    FLOWS[:] = list(flows)
    CTX.provider = FakeProvider(body, states, merged or {})
    CTX.cfg = dataclasses.replace(CTX.cfg, deps_strict_closed=strict)
    CTX.flow.set_data("worktree", {})
    try:
        worktree.run(CTX)
    except Reached:
        return "pass", None
    except FlowStop as exc:
        return "stop", exc
    return "pass", None


h = Harness("Flow v3 worktree dependency check")

# ---- T10: parity with requirement_status ------------------------------------------------------
DONE7 = [{"issue": 7, "status": "done"}]
CASES = [
    ("closed-unmerged", {7: "closed"}, {7: None}, [], True),
    ("merged", {7: "closed"}, {7: "abc123"}, [], True),
    ("done backfill", {7: "open"}, {}, DONE7, True),
    ("strict false", {7: "closed"}, {7: None}, [], False),
    ("open", {7: "open"}, {}, [], True),
]
for name, states, merged_pr, flows, strict in CASES:
    kind, exc = verdict("Depends on: #7\n", states, merged_pr, flows, strict)
    merged = [n for n, sha in merged_pr.items() if sha]
    st = tickets.requirement_status([7], flows, states, rows=(), merged=frozenset(merged),
                                    unverified={}, strict=strict)[0]
    ok = kind == ("pass" if st["met"] else "stop")
    if kind == "stop":
        ok = ok and exc.cls == "dependency" and "#7" in exc.reason and st["message"] in exc.reason
    h.test_result("parity with requirement_status: " + name, ok, "%s %r %r" % (kind, exc, st))

# ---- T11 ----------------------------------------------------------------------------------------
kind, exc = verdict("Depends on: #7\n", {7: "closed"}, {7: None})
h.test_result("closed without merged work stops with the closed-unmerged message",
              kind == "stop" and exc.cls == "dependency" and "reopen" in exc.reason
              and "link the merged PR" in exc.reason and "deps.strict_closed" in exc.reason, repr(exc))

kind, exc = verdict("Depends on: #7\n", {7: "closed"}, {7: ProviderError("boom")})
h.test_result("a failed merged_pr lookup stops with an unverified message",
              kind == "stop" and exc.cls == "dependency"
              and deps.message_for(7, "unverified", "could not read the merge state: boom") in exc.reason
              and "reopen" not in exc.reason, repr(exc))

verdict("Depends on: #7\n", {7: "closed"}, {7: None})
h.test_result("the base is fetched before dependencies are checked", EVENTS[:1] == ["fetch"], repr(EVENTS))

for line in ("Requires: #7", "Blocked by: #7"):
    kind, exc = verdict("Intro.\n\n%s\n" % line, {7: "open"})
    h.test_result("a '%s' line is a dependency" % line.split(":")[0],
                  kind == "stop" and exc.cls == "dependency" and "#7" in exc.reason, repr(exc))

# ---- stored rows and the Needs line ------------------------------------------------------------
kind, exc = verdict("Needs #7\n", {7: "open"})
h.test_result("a 'Needs #N' line with no registry row stops on an open #N",
              kind == "stop" and exc.cls == "dependency" and "#7" in exc.reason, repr(exc))

REPO = repoconfig.repo_name(TMP / "c")
tickets.add(REPO, 500, "T", "normal", [7])
kind, exc = verdict("Body.\n", {7: "open"})
h.test_result("a stored requirement stops the stage", kind == "stop" and "#7" in exc.reason, repr(exc))

tickets.set_state(REPO, 500, "removed")
kind, exc = verdict("Body.\n", {7: "open"})
h.test_result("a removed row's requirements are not read", kind == "pass", "%s %r" % (kind, exc))

tickets.registry_path(REPO).write_text("{not json")
kind, exc = verdict("Body.\n", {})
h.test_result("a corrupt ticket registry is a dependency stop",
              kind == "stop" and exc.cls == "dependency" and "registry" in exc.reason, repr(exc))

h.summarize_and_exit()
