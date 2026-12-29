#!/usr/bin/env python3
"""
A PR merged or closed by hand while flow3 is stopped repairing a red full check at merge.

Local provider with a temp bare origin and the fake claude. No network.
Run with: python3 tests/test_flow3_merge_repair_merged_pr.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-repairmerged-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, engine, gitops, heal, mergegate, runner, stages  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402

h = Harness("flow3 merge repair, PR merged or closed by hand")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]

BRANCH = "flow3/1-add-feature-x"
MAIN_RED = "tests/test_main.py::test_inherited\n"

# The scripted check: red.txt lists the tests failing on main; the branch's x.txt adds one until it says "fixed".
CHECK_PY = '''
import os, sys
from pathlib import Path
mode, files = sys.argv[1], sys.argv[2:]
files = [os.path.relpath(os.path.realpath(f), os.path.realpath(".")) for f in files]
red = Path("red.txt").read_text().split()
x = Path("x.txt")
if x.exists() and x.read_text() != "fixed\\n":
    red.append("tests/test_own.py::test_one")
if mode == "tests":
    red = [t for t in red if t.split("::")[0] in files]
for test in red:
    print("FAILED %s - assert 1 == 2" % test)
sys.exit(1 if red else 0)
'''


class Box:
    """A flow stopped while repairing: as `base-red` when main is red, else as `check` after two failed rounds."""

    def __init__(self, name: str, stop: str) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        cmd = "python3 %s/check.py" % self.ctl
        yml = ["provider: local", "check:", "  fast: '%s fast'" % cmd, "  full: '%s full'" % cmd,
               "  tests: '%s tests {files}'" % cmd, "  confirm_red: false", "  sweep_every: 0"]
        self.origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        fresh_repo(TMP, self.origin, self.clone, {
            ".claude/flow.yaml": "\n".join(yml) + "\n", "red.txt": MAIN_RED if stop == "base-red" else "",
            "tests/test_own.py": "# own\n", "tests/test_main.py": "# main\n"}, set_head=True)
        (self.origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
        (self.origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
        self.flow = FlowDir.create(name, 1, "Add feature X", self.clone)
        self.wt = TMP / (name + "-wt")
        gitops.create_worktree(self.clone, self.wt, BRANCH, "origin/main")
        for key, value in (("worktree", str(self.wt)), ("branch", BRANCH), ("base", "main")):
            self.flow.set(key, value)
        self.commit("x.txt", "fixed\n" if stop == "base-red" else "x\n")
        pr = context.build(self.flow).provider.open_pr(BRANCH, "main", "Add feature X", "body\n\nCloses #1")
        self.pr = pr.number
        self.flow.set("pr", pr.number)
        self.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X",
                                    "head": gitops.head_sha(self.wt)})
        self.flow.set_data("plan", {"plan": {"goal": "g", "units": [{"id": "u1", "title": "X",
                                                                     "files": ["x.txt"]}]}})
        self.flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
        script = self.ctl / "script.json"
        script.write_text(json.dumps({"calls": [
            {"role": "fixer", "write_files": {"x.txt": text}, "output": {"status": "done", "summary": "did it"}}
            for text in ("try 1\n", "try 2\n")]}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
        os.environ["FLOW3_FAKE_LOG"] = str(self.ctl / "calls.log")
        self.asked: List[Any] = []  # every time flow3 asked the provider to merge
        self.event(Event("merge_decision", decision="merge"))
        self.stopped(stop)

    def build_ctx(self, flow: FlowDir) -> Any:
        ctx = context.build(flow)
        real = ctx.provider.merge_pr

        def merge_pr(*args: Any) -> Any:
            self.asked.append(args)
            return real(*args)

        ctx.provider.merge_pr = merge_pr  # type: ignore[assignment]
        return ctx

    def event(self, event: Event) -> None:
        table = dict(stages.registry())
        table["ship"] = lambda ctx: StageResult("done", {})  # shipping again is not under test
        engine.run_flow(self.flow, event, table, self.build_ctx)

    def stopped(self, cls: str) -> None:
        state = self.flow.flow_state()
        assert state.status == "stopped" and state.stop is not None and state.stop.cls == cls, state
        assert state.stage == "merge_repair", state

    def commit(self, path: str, text: str) -> None:
        (self.wt / path).write_text(text)
        gitops.commit_all(self.wt, "Issue #1: " + path)
        gitops.push(self.wt, BRANCH)

    def merge_by_hand(self) -> None:
        context.build(self.flow).provider.merge_pr(self.pr, gitops.head_sha(self.wt), "Add feature X")

    def set_pr_state(self, value: str) -> None:
        path = self.origin / "flow3" / "prs" / ("%d.json" % self.pr)
        path.write_text(json.dumps(dict(json.loads(path.read_text()), state=value)))

    def agent_calls(self) -> List[str]:
        log = self.ctl / "calls.log"
        roles = [json.loads(line)["role"] for line in log.read_text().splitlines()] if log.exists() else []
        return [r for r in roles if r == "fixer" or "judge" in r]

    def done(self) -> None:
        assert self.flow.flow_state().status == "done", self.flow.flow_state()
        assert self.asked == [], self.asked

    def kept(self) -> None:
        assert self.wt.is_dir(), "the worktree was removed"
        assert gitops.git(["rev-parse", "-q", "--verify", "refs/heads/" + BRANCH], self.clone, check=False)
        warnings = self.flow.data("merge").get("warnings")
        assert warnings and BRANCH in " ".join(warnings), warnings


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


@case("T22 a hand fix merged by hand after a check or base-red stop ends as done and keeps the unjudged commits")
def _hand_fix() -> None:
    for name, stop, path, text in (("h1", "check", "x.txt", "fixed\n"), ("h2", "base-red", "red.txt", "")):
        b = Box(name, stop)
        calls = b.agent_calls()
        b.commit(path, text)
        head = gitops.head_sha(b.wt)
        b.merge_by_hand()

        b.event(Event("resume"))

        b.done()
        assert b.agent_calls() == calls, (stop, b.agent_calls())
        b.kept()
        gitops.git(["merge-base", "--is-ancestor", head, "refs/heads/" + BRANCH], b.clone)


@case("T24 T23 a closed PR stops until reopened; a hand merge then removes a clean worktree, keeps edits")
def _closed_then_merged() -> None:
    b = Box("c1", "base-red")
    b.set_pr_state("closed")
    b.event(Event("resume"))
    state = b.flow.flow_state()
    assert state.status == "stopped" and state.stop is not None and state.stage == "merge_repair", state
    advice = " ".join([state.stop.reason] + list(state.stop.tried)).lower()
    assert "reopen" in advice, advice
    assert any(word in advice for word in ("away", "remove", "abandon")), advice

    b.set_pr_state("open")
    b.event(Event("resume"))
    b.stopped("base-red")  # the repair went on: main is still red

    b.merge_by_hand()
    b.event(Event("resume"))
    b.done()
    assert not b.wt.exists(), "the worktree was left behind"
    assert not gitops.git(["rev-parse", "-q", "--verify", "refs/heads/" + BRANCH], b.clone, check=False)

    b = Box("c2", "base-red")
    b.merge_by_hand()
    (b.wt / "notes.txt").write_text("unsaved\n")
    b.event(Event("resume"))
    b.done()
    b.kept()
    assert gitops.git(["show", "refs/heads/%s:notes.txt" % BRANCH], b.clone) == "unsaved"


@case("T23 --commit keeps the edits too; an open PR, a git operation or protected edits still refuse a resume")
def _dirty_resume_limits() -> None:
    def refused(box: Box) -> None:
        head = gitops.head_sha(box.wt)
        try:
            box.event(Event("resume"))
        except engine.ResumeRefused:
            pass
        else:
            raise AssertionError("the resume was not refused")
        assert gitops.head_sha(box.wt) == head, "something was committed"
        assert box.flow.flow_state().stage == "merge_repair"

    b = Box("d1", "base-red")
    (b.wt / "notes.txt").write_text("unsaved\n")
    refused(b)  # the PR is still open
    b.merge_by_hand()
    git_dir = Path(gitops.git(["rev-parse", "--absolute-git-dir"], b.wt))
    (git_dir / "MERGE_HEAD").write_text(gitops.head_sha(b.wt) + "\n")
    refused(b)  # an unfinished merge
    (git_dir / "MERGE_HEAD").unlink()
    b.flow.set_data(engine.DEAD_DRIVER_MARKER, {"since": "2026-01-01T00:00:00+00:00"})
    (b.wt / ".claude" / "flow.yaml").write_text("provider: local\n")
    refused(b)  # a protected file a dead driver may have written
    gitops.git(["checkout", "--", ".claude/flow.yaml"], b.wt)
    b.event(Event("resume", commit=True))
    b.done()
    b.kept()
    assert gitops.git(["show", "refs/heads/%s:notes.txt" % BRANCH], b.clone) == "unsaved"


h.summarize_and_exit()
