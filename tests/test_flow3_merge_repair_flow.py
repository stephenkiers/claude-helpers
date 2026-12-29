#!/usr/bin/env python3
"""
A red full check at merge is repaired outside the merge line, then the human is asked again.

Local provider with a temp bare origin and the fake claude. No network.
Run with: python3 tests/test_flow3_merge_repair_flow.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-repairtest-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, engine, gitops, heal, human_steps, mergegate, runner, stages  # noqa: E402
from scripts.flow3 import repair_record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402
from scripts.workflow import merge_line  # noqa: E402

h = Harness("flow3 merge repair")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]

# The scripted check (and, as mode "fixer", a probe). Every run logs whether another flow could take the merge
# line at that moment. It is red while the branch's x.txt is not "fixed"; on the base there is no x.txt.
CHECK_PY = '''
import os, sys
from pathlib import Path
sys.path.insert(0, %r)
from scripts.workflow import merge_line
d, mode = sys.argv[1], sys.argv[2]
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)
state = Path(open(d + "/statedir").read())
try:
    with merge_line.hold(state, pr=99, branch="other", worktree="/tmp/other", kind="flow3", flow="other",
                         poll_secs=0.05, max_wait_secs=0.3):
        line = "free"
except merge_line.LineTimeout:
    line = "held"
open(d + "/runs", "a").write(mode + " " + line + "\\n")
x = Path("x.txt")
if mode != "fixer" and x.exists() and x.read_text() != "fixed\\n":
    print("FAILED tests/test_own.py::test_one - assert 1 == 2")
    sys.exit(1)
''' % str(ROOT)


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A shipped flow waiting at the merge gate, whose own branch turns the full check red."""

    def __init__(self, name: str, confirm_red: str, fixes: List[str], issue_body: str = "body\n") -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        cmd = "python3 %s/check.py %s" % (self.ctl, self.ctl)
        yml = ["provider: local", "check:", "  fast: '%s fast'" % cmd, "  full: '%s full'" % cmd,
               "  tests: '%s tests {files}'" % cmd, "  confirm_red: %s" % confirm_red, "  sweep_every: 0"]
        self.origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        fresh_repo(TMP, self.origin, self.clone, {".claude/flow.yaml": "\n".join(yml) + "\n",
                                                  "tests/test_own.py": "# own\n"}, set_head=True)
        (self.ctl / "statedir").write_text(str(merge_line.state_dir_for(self.clone)))
        (self.origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
        (self.origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\n" + issue_body)
        self.flow = FlowDir.create(name, 1, "Add feature X", self.clone)
        branch = "flow3/1-add-feature-x"
        self.wt = TMP / (name + "-wt")
        gitops.create_worktree(self.clone, self.wt, branch, "origin/main")
        for key, value in (("worktree", str(self.wt)), ("branch", branch), ("base", "main")):
            self.flow.set(key, value)
        (self.wt / "x.txt").write_text("x\n")
        gitops.commit_all(self.wt, "Issue #1: Add feature X")
        gitops.push(self.wt, branch)
        self.provider = context.build(self.flow).provider
        pr = self.provider.open_pr(branch, "main", "Add feature X", "body\n\nCloses #1")
        self.flow.set("pr", pr.number)
        self.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X",
                                    "head": gitops.head_sha(self.wt)})
        self.flow.set_data("plan", {"plan": {"goal": "g", "units": [{"id": "u1", "title": "X",
                                                                     "files": ["x.txt"]}]}})
        self.flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
        script = self.ctl / "script.json"
        script.write_text(json.dumps({"calls": [
            {"role": "fixer", "run": "%s fixer" % cmd, "write_files": {"x.txt": text},
             "output": {"status": "done", "summary": "did it"}} for text in fixes]}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
        self.asked: List[Any] = []  # every time the provider was asked to merge

    def build_ctx(self, flow: FlowDir) -> Any:
        ctx = context.build(flow)
        real = ctx.provider.merge_pr

        def merge_pr(*args: Any) -> Any:
            self.asked.append(args)
            return real(*args)

        ctx.provider.merge_pr = merge_pr  # type: ignore[assignment]
        return ctx

    def merge(self, expect_head: str = "") -> None:
        table = dict(stages.registry())
        table["ship"] = lambda ctx: StageResult("done", {})  # shipping again is not under test
        engine.run_flow(self.flow, Event("merge_decision", decision="merge", expect_head=expect_head),
                        table, self.build_ctx)

    def runs(self) -> List[str]:
        return (self.ctl / "runs").read_text().splitlines()

    def main_files(self) -> List[str]:
        return sh(["git", "ls-tree", "-r", "--name-only", "main"], self.origin).split()


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


@case("T1 T2 T9 T14 a red of the ticket's own is fixed off the merge line, then needs a new merge decision")
def _repaired() -> None:
    b = Box("r1", "false", ["fixed\n"], issue_body="## Human steps\n- [ ] Flip the switch (before the merge)\n")
    human_steps.sync(b.flow, b.provider.get_issue(1))
    step = human_steps.load(b.flow).steps[0].id
    human_steps.complete(b.flow, step, None, now="2026-01-01T00:00:00Z")
    old_head = gitops.head_sha(b.wt)

    b.merge()

    state = b.flow.flow_state()
    assert state.status == "merge_gate", (state, b.runs())
    assert b.asked == [] and "x.txt" not in b.main_files()
    new_head = gitops.head_sha(b.wt)
    assert new_head != old_head and (b.wt / "x.txt").read_text() == "fixed\n"
    runs = b.runs()
    assert runs[0] == "full held", runs  # the merge's own check, the only one under the line
    assert {"tests free", "fixer free", "full free"} <= set(runs[1:]), runs
    assert all(r.endswith(" free") for r in runs[1:]), runs

    human_steps.reopen(b.flow, step)  # raises if the repaired flow still counts the gate as passed
    try:
        b.merge()
    except ValueError as exc:
        assert "Flip the switch" in str(exc), exc
    else:
        raise AssertionError("merged over a reopened before-merge step")
    human_steps.complete(b.flow, step, None, now="2026-01-02T00:00:00Z")

    b.merge(expect_head=old_head)
    assert b.asked == [] and "x.txt" not in b.main_files(), "the old approval merged the new head"
    assert b.flow.flow_state().status == "merge_gate", b.flow.flow_state()

    b.merge(expect_head=new_head)
    assert b.flow.flow_state().status == "done", b.flow.flow_state()
    assert len(b.asked) == 1 and "x.txt" in b.main_files()


@case("T10 still red after two rounds stops as check and names exactly what ran")
def _still_red() -> None:
    b = Box("r2", "true", ["try 1\n", "try 2\n", "try 3\n"])

    b.merge()

    stop = b.flow.flow_state().stop
    assert stop is not None and stop.cls == "check", (b.flow.flow_state(), b.runs())
    tried = list(stop.tried)
    assert [t for t in tried if t.startswith("fixer round")] == ["fixer round 1", "fixer round 2"], tried
    assert len([t for t in tried if "re-ran" in t]) == 1, tried
    runs = [r.split()[0] for r in b.runs()]
    assert runs.count("fixer") == 2, runs
    assert runs.count("full") == 4, runs  # the merge's run, its one re-run, one after each round
    assert b.asked == [] and "x.txt" not in b.main_files()


@case("after a repair, a merge with no expected head merges in one go, sign-off items or not")
def _no_expect_head() -> None:
    for name, body in (("r3", "body\n"), ("r4", "## Human steps\n- [ ] Flip the switch (before the merge)\n")):
        b = Box(name, "false", ["fixed\n"], issue_body=body)
        human_steps.sync(b.flow, b.provider.get_issue(1))
        for step in human_steps.load(b.flow).steps:
            human_steps.complete(b.flow, step.id, None, now="2026-01-01T00:00:00Z")
        b.merge()
        assert b.flow.flow_state().status == "merge_gate", (name, b.flow.flow_state())
        b.merge()
        assert b.flow.flow_state().status == "done", (name, b.flow.flow_state())
        assert len(b.asked) == 1 and "x.txt" in b.main_files(), name


@case("a send-back after a repair shows no repair block any more")
def _send_back() -> None:
    b = Box("r5", "false", ["fixed\n"])
    b.merge()
    ctx = b.build_ctx(b.flow)
    assert repair_record.view(b.flow, b.wt, ctx.cfg) is not None
    table = dict(stages.registry())
    table["fix"] = lambda c: StageResult("needs_human", {})  # the fix itself is not under test
    engine.run_flow(b.flow, Event("merge_decision", decision="send_back"), table, b.build_ctx)
    assert repair_record.view(b.flow, b.wt, ctx.cfg) is None


h.summarize_and_exit()
