#!/usr/bin/env python3
"""
A red full check at merge is compared with main before any fixer is called.

Local provider with a temp bare origin and the fake claude. No network.
Run with: python3 tests/test_flow3_merge_repair_base.py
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
TMP = Path(temp_dir(prefix="flow3-repairbase-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, engine, failing_files, gitops, heal, mainsweep, mergegate  # noqa: E402
from scripts.flow3 import questions, repair_record, runner, stages  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import merge_repair  # noqa: E402
from scripts.flow3.types import Event, FlowState, FlowStop, StageResult  # noqa: E402

mainsweep._spawn = lambda args, log: 4243  # a due sweep is not started for real

h = Harness("flow3 merge repair against main")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]

# The scripted check. The tree's red.txt lists the failing tests that are committed (main's). Only the branch has
# x.txt. The control files "own" and "fullonly" add branch failures, each line "<test> <file whose presence fixes it>".
CHECK_PY = '''
import os, sys
from pathlib import Path
d, mode, files = Path(sys.argv[1]), sys.argv[2], sys.argv[3:]
files = [os.path.relpath(os.path.realpath(f), os.path.realpath(".")) for f in files]
with open(d / "runs", "a") as log:
    log.write(mode + "\\n")
if mode == "fixer":
    sys.exit(0)
branch = Path("x.txt").exists()
if mode == "full" and (d / "unnamed").exists() and Path("x.txt").read_text() != "fixed\\n":
    print("boom")
    sys.exit(1)
if mode == "tests" and not branch and (d / "norun").exists():
    print("sh: nope: command not found")
    sys.exit(127)
red = Path("red.txt").read_text().split()
for flag in ["own"] + (["fullonly"] if mode == "full" else []):
    if branch and (d / flag).exists():
        rows = [line.split() for line in (d / flag).read_text().splitlines()]
        red += [test for test, fix in rows if not Path(fix).exists()]
if mode == "full" and (d / "once").exists():
    (d / "once").unlink()
    red.append("tests/test_own.py::test_one")
if mode == "tests" and not branch and (d / "flaky").exists():
    (d / "flaky").unlink()
    red.append("tests/test_own.py::test_one")
if mode == "tests":
    red = [t for t in red if t.split("::")[0] in files]
message = "assert 3 == 4" if branch and (d / "othermsg").exists() else "assert 1 == 2"
for test in red:
    print("FAILED %s - %s" % (test, message))
sys.exit(1 if red else 0)
'''


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A shipped flow waiting at the merge gate."""

    def __init__(self, name: str, red: str, x: str, sweep_every: int, fixes: List[Dict[str, str]]) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        cmd = "python3 %s/check.py %s" % (self.ctl, self.ctl)
        yml = ["provider: local", "check:", "  fast: '%s fast'" % cmd, "  full: '%s full'" % cmd,
               "  tests: '%s tests {files}'" % cmd, "  confirm_red: false", "  sweep_every: %d" % sweep_every]
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        fresh_repo(TMP, origin, self.clone, {".claude/flow.yaml": "\n".join(yml) + "\n", "red.txt": red,
                                             "tests/test_own.py": "# own\n", "tests/test_main.py": "# main\n"},
                   set_head=True)
        (origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
        (origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
        self.flow = FlowDir.create(name, 1, "Add feature X", self.clone)
        branch = "flow3/1-add-feature-x"
        self.wt = TMP / (name + "-wt")
        gitops.create_worktree(self.clone, self.wt, branch, "origin/main")
        for key, value in (("worktree", str(self.wt)), ("branch", branch), ("base", "main")):
            self.flow.set(key, value)
        (self.wt / "x.txt").write_text(x)
        gitops.commit_all(self.wt, "Issue #1: Add feature X")
        gitops.push(self.wt, branch)
        pr = context.build(self.flow).provider.open_pr(branch, "main", "Add feature X", "body\n\nCloses #1")
        self.flow.set("pr", pr.number)
        self.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X",
                                    "head": gitops.head_sha(self.wt)})
        self.flow.set_data("plan", {"plan": {"goal": "g", "units": [{"id": "u1", "title": "X",
                                                                     "files": ["x.txt"]}]}})
        self.flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
        script = self.ctl / "script.json"
        script.write_text(json.dumps({"calls": [
            {"role": "fixer", "run": "%s fixer" % cmd, "write_files": files,
             "output": {"status": "done", "summary": "did it"}} for files in fixes]}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(script)

    def event(self, event: Event) -> List[str]:
        """Run the flow on `event` and return the check runs it made."""
        log = self.ctl / "runs"
        log.write_text("")
        table = dict(stages.registry())
        table["ship"] = lambda ctx: StageResult("done", {})  # shipping again is not under test
        engine.run_flow(self.flow, event, table, context.build)
        return log.read_text().split()

    def merge(self) -> List[str]:
        return self.event(Event("merge_decision", decision="merge", expect_head=gitops.head_sha(self.wt)))

    def advance_main(self, path: str, text: str) -> str:
        (self.clone / path).write_text(text)
        sh(["git", "add", path], self.clone)
        sh(["git", "commit", "-qm", "main: " + path], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        return sh(["git", "rev-parse", "HEAD"], self.clone)

    def base_red(self) -> str:
        """Asserts the flow stopped as base-red and returns the stop's text."""
        state = self.flow.flow_state()
        assert state.status == "stopped" and state.stop is not None and state.stop.cls == "base-red", state
        return " ".join([state.stop.reason] + list(state.stop.tried))


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


@case("T3 T25 T19 main's own red stops as base-red, holds other flows, and clears once main is green")
def _main_red() -> None:
    b = Box("m1", "tests/test_main.py::test_inherited\n", "fixed\n", 5, [])
    main = sh(["git", "rev-parse", "origin/main"], b.clone)
    head = gitops.head_sha(b.wt)
    state_path = mainsweep.state_path(b.clone)
    assert state_path is not None
    state_path.mkdir(parents=True)  # a directory where the file goes: the red cannot be saved

    runs = b.merge()

    text = b.base_red()
    assert "tests/test_main.py" in text and main[:7] in text, text
    assert "not recorded" in text or "not be recorded" in text or "not saved" in text, text
    assert "fixer" not in runs and gitops.head_sha(b.wt) == head, runs
    state_path.rmdir()

    runs = b.event(Event("resume"))
    b.base_red()
    assert mainsweep.current_hold(b.clone, 5), "other flows are not held"

    runs = b.event(Event("resume"))
    text = b.base_red()
    assert "tests/test_main.py" in text and main[:7] in text, text
    assert "fixer" not in runs and gitops.head_sha(b.wt) == head, runs

    fixed = b.advance_main("red.txt", "")
    mainsweep.write_state(state_path, mainsweep.next_state(
        mainsweep.read_state(b.clone), fixed, "green", [], "2026-01-01T00:00:00+00:00"))
    runs = b.event(Event("resume"))
    assert b.flow.flow_state().status == "merge_gate", (b.flow.flow_state(), runs)
    assert "full" in runs and "fixer" not in runs, runs
    sh(["git", "merge-base", "--is-ancestor", fixed, "HEAD"], b.wt)


@case("T4 T13 T12 an unclear or passing-alone red reaches a fixer; a mixed red stops with two lists")
def _compared() -> None:
    b = Box("m2", "", "x\n", 0, [{"x.txt": "fixed\n"}, {"n.txt": "n\n"}, {"y.txt": "y\n"}])
    seen: Dict[str, Any] = {}
    real = {name: getattr(failing_files, name) for name in ("name_files", "compare")}

    def spy(name: str) -> Callable[..., Any]:
        def call(*args: Any, **kw: Any) -> Any:
            seen[name] = real[name](*args, **kw)
            return seen[name]
        return call

    def repaired(runs: List[str]) -> None:
        assert b.flow.flow_state().status == "merge_gate", (b.flow.flow_state(), runs)

    def saved(reason: str) -> None:
        record = json.dumps(repair_record.load(b.flow))
        assert reason and json.dumps(reason)[1:-1] in record, (reason, record)

    for name in real:
        setattr(failing_files, name, spy(name))
    try:
        (b.ctl / "unnamed").write_text("")  # T4: the output names no file
        runs = b.merge()
        repaired(runs)
        assert runs.count("fixer") == 1, runs
        saved(seen["name_files"].reason)
        (b.ctl / "unnamed").unlink()

        (b.ctl / "norun").write_text("")  # T4: the check on main cannot run
        (b.ctl / "own").write_text("tests/test_own.py::test_one n.txt\n")
        b.advance_main("a.txt", "a\n")
        runs = b.merge()
        repaired(runs)
        assert runs.count("fixer") == 1 and seen["compare"].verdict == "unknown", (runs, seen)
        saved(seen["compare"].reason)
        (b.ctl / "norun").unlink()

        (b.ctl / "once").write_text("")  # T13: passes alone, then the full check is green
        b.advance_main("b.txt", "b\n")
        runs = b.merge()
        repaired(runs)
        assert "fixer" not in runs and "full" in runs[runs.index("tests"):], runs

        (b.ctl / "fullonly").write_text("tests/test_own.py::test_one y.txt\n")  # T13: still red in full
        b.advance_main("c.txt", "c\n")
        runs = b.merge()
        repaired(runs)
        alone = runs.index("tests")
        assert runs.count("fixer") == 1 and "full" in runs[alone:runs.index("fixer")], runs

        (b.ctl / "own").write_text("tests/test_own.py::test_one z.txt\ntests/test_main.py::test_new z.txt\n")
        main = b.advance_main("red.txt", "tests/test_main.py::test_inherited\n")  # T12: red on both sides
        runs = b.merge()
        text = b.base_red()
        assert "fixer" not in runs, runs
        found = seen["compare"]
        assert found.verdict == "mixed" and "tests/test_main.py" in found.base_files, found
        assert "tests/test_own.py" in found.branch_files, found
        only = str(found.branch_only_names.get("tests/test_main.py"))
        assert "test_new" in only and "test_inherited" not in only, found
        for want in ("tests/test_main.py", "tests/test_own.py", "test_new", main[:7]):
            assert want in text, (want, text)
    finally:
        for name, fn in real.items():
            setattr(failing_files, name, fn)


@case("the same test failing with another message is still main's")
def _other_message() -> None:
    b = Box("b1", "tests/test_main.py::test_inherited\n", "fixed\n", 0, [])
    (b.ctl / "othermsg").write_text("")
    runs = b.merge()
    b.base_red()
    assert "fixer" not in runs, runs


@case("a test that fails on main only once is not main's")
def _flaky_on_main() -> None:
    b = Box("b2", "", "x\n", 5, [{"n.txt": "n\n"}])
    (b.ctl / "own").write_text("tests/test_own.py::test_one n.txt\n")
    (b.ctl / "flaky").write_text("")
    runs = b.merge()
    assert b.flow.flow_state().status == "merge_gate", (b.flow.flow_state(), runs)
    assert runs.count("fixer") == 1 and mainsweep.current_red(b.clone, 5) is None, runs


@case("an environment fault on either side of the comparison stops the flow with no fixer")
def _environment() -> None:
    real_git, real_run_once = gitops.git, heal.run_once

    def no_base_worktree(args: List[str], *rest: Any, **kw: Any) -> Any:
        if args[:3] == ["worktree", "add", "--detach"] and str(args[3]).endswith("/base"):
            raise gitops.GitError("no space left")
        return real_git(args, *rest, **kw)

    def no_branch_run(ctx: Any, mode: str, *rest: Any, **kw: Any) -> Any:
        if mode == failing_files._BRANCH_MODE:
            raise FlowStop("environment", "no disk", resumable=True)
        return real_run_once(ctx, mode, *rest, **kw)

    for name, patched in (("b3", (no_base_worktree, real_run_once)), ("b4", (real_git, no_branch_run))):
        b = Box(name, "", "x\n", 0, [{"n.txt": "n\n"}])
        (b.ctl / "own").write_text("tests/test_own.py::test_one n.txt\n")
        gitops.git, heal.run_once = patched
        try:
            runs = b.merge()
        finally:
            gitops.git, heal.run_once = real_git, real_run_once
        stop = b.flow.flow_state().stop
        assert stop is not None and stop.cls == "environment", (name, b.flow.flow_state())
        assert "fixer" not in runs, (name, runs)


@case("main recorded red between rounds stops the next round, and a resume on a green main goes on")
def _red_between_rounds() -> None:
    b = Box("b5", "", "x\n", 5, [{"m.txt": "m\n"}, {"n.txt": "n\n"}])
    (b.ctl / "own").write_text("tests/test_own.py::test_one n.txt\n")
    real_round = merge_repair._round

    def round_then_red(ctx: Any, current: Any) -> Any:
        result = real_round(ctx, current)
        tip = b.advance_main("red.txt", "tests/test_own.py::test_one\n")
        log = b.ctl / "red.log"
        log.write_text("FAILED tests/test_own.py::test_one - assert 1 == 2\n")
        named = failing_files.name_files(log.read_text(), False, b.clone, ctx.cfg)
        assert mainsweep.report_red(b.clone, "main", tip, named.files, named.names, str(log), "test")
        return result

    merge_repair._round = round_then_red  # type: ignore[assignment]
    try:
        runs = b.merge()
    finally:
        merge_repair._round = real_round  # type: ignore[assignment]
    b.base_red()
    assert runs.count("fixer") == 1, runs

    green = b.advance_main("red.txt", "")
    state_path = mainsweep.state_path(b.clone)
    assert state_path is not None
    mainsweep.write_state(state_path, mainsweep.next_state(
        mainsweep.read_state(b.clone), green, "green", [], "2026-01-01T00:00:00+00:00"))
    runs = b.event(Event("resume"))
    assert b.flow.flow_state().status == "merge_gate", (b.flow.flow_state(), runs)
    assert runs.count("fixer") == 1, runs
    sh(["git", "merge-base", "--is-ancestor", green, "HEAD"], b.wt)


@case("check files that only main or the branch's own work changed are not asked about on a base-red resume")
def _main_check_files() -> None:
    b = Box("b6", "tests/test_main.py::test_inherited\n", "fixed\n", 5, [])
    (b.wt / "Makefile").write_text("own:\n")
    gitops.commit_all(b.wt, "the ticket's own check file")
    gitops.push(b.wt, "flow3/1-add-feature-x")
    b.flow.set_data("ship", dict(b.flow.data("ship"), head=gitops.head_sha(b.wt)))
    b.merge()
    b.base_red()
    b.advance_main("justfile", "main:\n")
    green = b.advance_main("red.txt", "")
    state_path = mainsweep.state_path(b.clone)
    assert state_path is not None
    mainsweep.write_state(state_path, mainsweep.next_state(
        mainsweep.read_state(b.clone), green, "green", [], "2026-01-01T00:00:00+00:00"))
    runs = b.event(Event("resume"))
    assert b.flow.flow_state().status == "merge_gate", (b.flow.flow_state(), runs)
    assert questions.open_batch(b.flow) is None
    assert (b.wt / "justfile").read_text() == "main:\n" and (b.wt / "Makefile").read_text() == "own:\n"


h.summarize_and_exit()
