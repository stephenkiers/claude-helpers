#!/usr/bin/env python3
"""
A repair of a red full check at merge that is killed, blocked or held keeps its two-round bound on resume.

Local provider with a temp bare origin and the fake claude. No network.
Run with: python3 tests/test_flow3_merge_repair_resume.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import shlex
import signal
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-repairresume-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, engine, gitops, heal, hold, mergegate, runner, stages  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402

h = Harness("flow3 merge repair resume")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]

# The scripted check: red while the branch's x.txt is not "fixed". On the base there is no x.txt.
CHECK_PY = '''
import sys
from pathlib import Path
open(sys.argv[1] + "/runs", "a").write(sys.argv[2] + "\\n")
x = Path("x.txt")
if x.exists() and x.read_text() != "fixed\\n":
    print("FAILED tests/test_own.py::test_one - assert 1 == 2")
    sys.exit(1)
'''

OWN_TEST = "def test_one():\n    assert 1 == 1\n"
WEAKENED = {"tests/test_own.py": "def test_one():\n    pass\n"}
WEAKENS = {"role": "edit_judge", "output": {"edits": [
    {"file": "tests/test_own.py", "verdict": "weakens", "reason": "the assertion was removed",
     "no_longer_proven": "that one equals one"}]}}
DONE = {"status": "done", "summary": "did it"}


def fixer(files: Dict[str, str], **extra: Any) -> Dict[str, Any]:
    return dict({"role": "fixer", "write_files": files, "output": DONE}, **extra)


class Box:
    """A shipped flow waiting at the merge gate, whose own branch turns the full check red."""

    def __init__(self, name: str) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        cmd = "python3 %s/check.py %s" % (self.ctl, self.ctl)
        yml = ["provider: local", "check:", "  fast: '%s fast'" % cmd, "  full: '%s full'" % cmd,
               "  tests: '%s tests {files}'" % cmd, "  confirm_red: false", "  sweep_every: 0"]
        self.origin = TMP / (name + "-origin.git")
        clone = TMP / name
        fresh_repo(TMP, self.origin, clone, {".claude/flow.yaml": "\n".join(yml) + "\n",
                                             "tests/test_own.py": OWN_TEST}, set_head=True)
        (self.origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
        (self.origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
        self.flow = FlowDir.create(name, 1, "Add feature X", clone)
        branch = "flow3/1-add-feature-x"
        self.wt = TMP / (name + "-wt")
        gitops.create_worktree(clone, self.wt, branch, "origin/main")
        for key, value in (("worktree", str(self.wt)), ("branch", branch), ("base", "main")):
            self.flow.set(key, value)
        (self.wt / "x.txt").write_text("x\n")
        gitops.commit_all(self.wt, "Issue #1: Add feature X")
        gitops.push(self.wt, branch)
        pr = context.build(self.flow).provider.open_pr(branch, "main", "Add feature X", "body\n\nCloses #1")
        self.flow.set("pr", pr.number)
        self.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X",
                                    "head": gitops.head_sha(self.wt)})
        self.flow.set_data("plan", {"plan": {"goal": "g", "units": [{"id": "u1", "title": "X",
                                                                     "files": ["x.txt"]}]}})
        self.flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))

    def script(self, *calls: Dict[str, Any]) -> None:
        path = self.ctl / "script.json"
        path.write_text(json.dumps({"calls": list(calls)}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        os.environ["FLOW3_FAKE_LOG"] = str(self.ctl / "calls.log")

    def event(self, event: Event) -> List[str]:
        """Run the flow on `event` and return the check runs it made."""
        log = self.ctl / "runs"
        log.write_text("")
        table = dict(stages.registry())
        table["ship"] = lambda ctx: StageResult("done", {})  # shipping again is not under test
        engine.run_flow(self.flow, event, table, context.build)
        return log.read_text().split()

    def fixer_calls(self) -> int:
        lines = (self.ctl / "calls.log").read_text().splitlines()
        return sum(1 for line in lines if json.loads(line)["role"] == "fixer")

    def stopped(self, cls: str) -> None:
        state = self.flow.flow_state()
        assert state.status == "stopped" and state.stop is not None and state.stop.cls == cls, state
        assert state.stage == "merge_repair", state

    def judged_and_reverted(self) -> None:
        """A resume judges the left-over test edit before any check, reverts it and stops."""
        runs = self.event(Event("resume"))
        self.stopped("protected")
        assert runs == [], runs
        assert (self.wt / "tests" / "test_own.py").read_text() == OWN_TEST

    def not_merged(self) -> None:
        files = gitops.git(["ls-tree", "-r", "--name-only", "main"], self.origin).split()
        assert "x.txt" not in files, files


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


@case("T5 T6 a driver killed in round one has its test edit judged on resume, then has one round left")
def _killed() -> None:
    b = Box("k1")
    # The driver is killed while round one's test edit is being judged.
    kill = "python3 -c %s" % shlex.quote(
        "import json, os; os.kill(json.load(open(%r))['pid'], %d)"
        % (str(b.flow.path / ".driver.json"), int(signal.SIGKILL)))
    b.script(fixer(dict(WEAKENED, **{"x.txt": "try 1\n"})), {"role": "edit_judge", "run": kill},
             WEAKENS, fixer({"x.txt": "try 2\n"}), fixer({"x.txt": "try 3\n"}))
    sys.stdout.flush()
    sys.stderr.flush()
    child = os.fork()
    if child == 0:
        try:
            b.event(Event("merge_decision", decision="merge"))
        finally:
            os._exit(0)
    status = os.waitpid(child, 0)[1]
    assert os.WIFSIGNALED(status), (status, b.flow.flow_state())

    b.judged_and_reverted()

    b.event(Event("resume"))
    b.stopped("check")
    assert b.fixer_calls() == 2, b.fixer_calls()
    b.event(Event("resume"))
    assert b.fixer_calls() == 2, "a third round started"
    b.not_merged()


@case("T11 T6 a hold in round one stops before round two; a blocked round's test edit is judged on resume")
def _held_then_blocked() -> None:
    b = Box("k2")
    repo = b.flow.path.parent.name
    place = "python3 -c %s" % shlex.quote(
        "import sys; sys.path.insert(0, %r); from scripts.flow3 import hold; hold.place(%r, 'ticket', 1)"
        % (str(ROOT), repo))
    blocked = {"status": "blocked", "summary": "stuck",
               "blocked": {"needs": "human", "reason": "a decision is needed"}}
    b.script(fixer({"x.txt": "try 1\n"}, run=place), fixer(WEAKENED, output=blocked), WEAKENS,
             fixer({"x.txt": "try 3\n"}))

    b.event(Event("merge_decision", decision="merge"))
    b.stopped("held")
    assert b.fixer_calls() == 1, b.fixer_calls()

    assert hold.lift(repo, "ticket", 1) is not None
    b.event(Event("resume"))
    b.stopped("human")
    assert b.fixer_calls() == 2, b.fixer_calls()
    b.not_merged()

    b.judged_and_reverted()
    b.event(Event("resume"))
    assert b.fixer_calls() == 2, "a third round started"
    b.not_merged()


@case("a test a person edited by hand after a blocked round is neither judged nor reverted")
def _hand_edit() -> None:
    b = Box("k3")
    blocked = {"status": "blocked", "summary": "stuck",
               "blocked": {"needs": "human", "reason": "a decision is needed"}}
    b.script(fixer({"x.txt": "try 1\n"}, output=blocked), fixer({"x.txt": "fixed\n"}))
    b.event(Event("merge_decision", decision="merge"))
    b.stopped("human")
    (b.wt / "tests" / "test_own.py").write_text(WEAKENED["tests/test_own.py"])
    gitops.commit_all(b.wt, "by hand")

    b.event(Event("resume"))

    assert b.flow.flow_state().status == "merge_gate", b.flow.flow_state()
    assert (b.wt / "tests" / "test_own.py").read_text() == WEAKENED["tests/test_own.py"]
    assert "edit_judge" not in (b.ctl / "calls.log").read_text()


@case("a renamed existing test is judged, and reverted when it weakens")
def _renamed_test() -> None:
    b = Box("k4")
    b.script(fixer({"x.txt": "fixed\n"}, run="mv tests/test_own.py tests/test_renamed.py"), WEAKENS)
    b.event(Event("merge_decision", decision="merge"))
    b.stopped("protected")
    assert (b.wt / "tests" / "test_own.py").read_text() == OWN_TEST
    b.not_merged()


h.summarize_and_exit()
