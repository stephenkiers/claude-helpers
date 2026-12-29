#!/usr/bin/env python3
"""
While main is recorded red (#1509), a flow leaves main's failures and main itself alone, except the marked fix ticket.

Local provider with a temp bare origin and the fake claude. No network.
Run with: python3 tests/test_flow3_main_red_pause.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-redpause-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, engine, failing_files, gitops, heal, mainsweep, mergegate  # noqa: E402
from scripts.flow3 import runner, stages  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, FlowStop  # noqa: E402

h = Harness("flow3 pause while main is red")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]

INHERITED = "tests/test_main.py::test_inherited\n"

# The scripted check. The tree's red.txt lists the failing tests that are committed (main's). The control file "own"
# adds one branch failure, "<test> <file whose presence fixes it>"; only the branch has x.txt.
CHECK_PY = '''
import sys
from pathlib import Path
d, mode, files = Path(sys.argv[1]), sys.argv[2], sys.argv[3:]
with open(d / "runs", "a") as log:
    log.write(mode + "\\n")
if mode == "fixer":
    sys.exit(0)
red = Path("red.txt").read_text().split()
if Path("x.txt").exists() and (d / "own").exists():
    test, fix = (d / "own").read_text().split()
    red += [] if Path(fix).exists() else [test]
if mode == "tests":
    red = [t for t in red if t.split("::")[0] in files]
message = "assert 3 == 4" if Path("x.txt").exists() and (d / "othermsg").exists() else "assert 1 == 2"
for test in red:
    print("FAILED %s - %s" % (test, message))
sys.exit(1 if red else 0)
'''


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A sandbox repo with ticket 1. `ship` then puts the branch at the merge gate with an open PR."""

    def __init__(self, name: str, red: str) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        self.cmd = "python3 %s/check.py %s" % (self.ctl, self.ctl)
        yml = ["provider: local", "check:", "  fast: '%s fast'" % self.cmd, "  full: '%s full'" % self.cmd,
               "  tests: '%s tests {files}'" % self.cmd, "  base: true", "  confirm_red: false", "  sweep_every: 5"]
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        fresh_repo(TMP, origin, self.clone, {".claude/flow.yaml": "\n".join(yml) + "\n", "red.txt": red,
                                             "tests/test_own.py": "# own\n", "tests/test_main.py": "# main\n"},
                   set_head=True)
        (origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
        (origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
        self.flow = FlowDir.create(name, 1, "Add feature X", self.clone)
        self.wt = TMP / (name + "-wt")

    def create_worktree(self) -> None:
        gitops.create_worktree(self.clone, self.wt, "flow3/1-add-feature-x", "origin/main")
        for key, value in (("worktree", str(self.wt)), ("branch", "flow3/1-add-feature-x"), ("base", "main")):
            self.flow.set(key, value)

    def ship(self) -> None:
        branch = str(self.flow.get("branch"))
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

    def advance_main(self, path: str, text: str) -> str:
        (self.clone / path).write_text(text)
        sh(["git", "add", path], self.clone)
        sh(["git", "commit", "-qm", "main: " + path], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        return sh(["git", "rev-parse", "HEAD"], self.clone)

    def mark_red(self, tip: str) -> None:
        log = self.ctl / "red.log"
        log.write_text("FAILED %s - assert 1 == 2\n" % INHERITED.strip())
        cfg = context.build(self.flow).cfg
        named = failing_files.name_files(log.read_text(), False, self.clone, cfg)
        assert mainsweep.report_red(self.clone, "main", tip, named.files, named.names, str(log), "test")

    def fast(self, fixes: str, tried: List[str]) -> List[int]:
        """The fast check, with a fixer that creates `fixes` (none when empty). Returns the fixer's rounds."""
        rounds: List[int] = []

        def fixer(run: Any, rnd: int) -> None:
            rounds.append(rnd)
            if fixes:
                (self.wt / fixes).write_text("fixed\n")

        heal.check(context.build(self.flow), "fast", fixer=fixer, raise_on_fail=False, tried=tried)
        return rounds

    def has(self, sha: str) -> bool:
        return subprocess.run(["git", "merge-base", "--is-ancestor", sha, "HEAD"], cwd=str(self.wt),
                              check=False).returncode == 0


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


@case("T28 T29 while main is red, main is not merged in and only main's own failure pauses the ticket")
def _paused() -> None:
    b = Box("p1", "")
    b.create_worktree()
    b.ship()
    b.mark_red(b.advance_main("red.txt", INHERITED))  # main breaks after the branch was cut

    def ship() -> None:
        assert stages.registry()["ship"](context.build(b.flow)).kind == "done"

    # A failure that is not main's goes to the fixer, and neither the fast check nor ship merges main in.
    (b.ctl / "own").write_text("tests/test_own.py::test_one n.txt\n")
    red_main = sh(["git", "rev-parse", "origin/main"], b.clone)
    assert b.fast("n.txt", []) == [1]
    assert not b.has(red_main), "the fast check merged a red main"
    ship()
    assert not b.has(red_main), "ship merged a red main"

    # Main is green again: both merge it in.
    green = b.advance_main("red.txt", "")
    state_path = mainsweep.state_path(b.clone)
    assert state_path is not None
    mainsweep.write_state(state_path, mainsweep.next_state(
        mainsweep.read_state(b.clone), green, "green", [], "2026-01-01T00:00:00+00:00"))
    (b.wt / "v.txt").write_text("v\n")  # a new tree, so no recorded pass is reused
    gitops.commit_all(b.wt, "more")
    (b.ctl / "own").write_text("tests/test_own.py::test_one w.txt\n")
    b.fast("w.txt", [])
    assert b.has(green), "the fast check did not merge a green main"
    later = b.advance_main("c.txt", "c\n")
    ship()
    assert b.has(later), "ship did not merge a green main"

    # The branch now fails on the failure recorded on main: base-red, with no fixer call.
    (b.ctl / "own").unlink()
    b.mark_red(b.advance_main("red.txt", INHERITED))
    (b.wt / "red.txt").write_text(INHERITED)
    gitops.commit_all(b.wt, "carry main's failure")
    rounds: List[int] = []
    try:
        heal.check(context.build(b.flow), "fast", fixer=lambda run, rnd: rounds.append(rnd))
    except FlowStop as exc:
        assert exc.cls == "base-red" and rounds == [], (exc, rounds)
    else:
        raise AssertionError("no base-red stop for a failure recorded on main")


@case("main's failing test pauses the ticket even when its message differs on the branch")
def _paused_other_message() -> None:
    b = Box("p3", "")
    b.create_worktree()
    b.ship()
    b.mark_red(b.advance_main("red.txt", INHERITED))
    (b.wt / "red.txt").write_text(INHERITED)
    gitops.commit_all(b.wt, "carry main's failure")
    (b.ctl / "othermsg").write_text("")
    rounds: List[int] = []
    try:
        heal.check(context.build(b.flow), "fast", fixer=lambda run, rnd: rounds.append(rnd))
    except FlowStop as exc:
        assert exc.cls == "base-red" and rounds == [], (exc, rounds)
    else:
        raise AssertionError("no base-red stop for a failure recorded on main")


@case("T30 the fix ticket starts on a red base, is not paused, and repairs main's failure at merge")
def _fix_ticket() -> None:
    b = Box("p2", INHERITED)
    b.mark_red(sh(["git", "rev-parse", "origin/main"], b.clone))
    assert mainsweep.set_fix_ticket(b.clone, 1)

    result = stages.registry()["worktree"](context.build(b.flow))
    assert result.kind == "done", result
    b.wt = Path(str(b.flow.get("worktree")))

    assert b.fast("", []), "the fix ticket was paused before its fixer"

    b.ship()
    fix: Dict[str, Any] = {"role": "fixer", "run": "%s fixer" % b.cmd, "write_files": {"red.txt": ""},
                           "output": {"status": "done", "summary": "fixed main"}}
    script = b.ctl / "script.json"
    script.write_text(json.dumps({"calls": [fix]}))
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
    (b.ctl / "runs").write_text("")

    engine.run_flow(b.flow, Event("merge_decision", decision="merge"), dict(stages.registry()), context.build)

    runs = (b.ctl / "runs").read_text().split()
    assert "fixer" in runs, (b.flow.flow_state(), runs)
    assert b.flow.flow_state().status == "merge_gate", (b.flow.flow_state(), runs)
    assert (b.wt / "red.txt").read_text() == ""


h.summarize_and_exit()
