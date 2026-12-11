#!/usr/bin/env python3
"""
`resume --commit` on a flow that is not stopped: it commits and goes back through ship where that is
safe, and refuses (changing nothing) where it is not.
"""
import _test_harness  # noqa: F401  (isolates direct runs)

import dataclasses
import os
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, engine, gitops, heal, runner  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
h = Harness("flow3 resume --commit on any status")
HAND = "src/hand.py"
KEEP = "src/keep.py"
COMMIT = Event("resume", commit=True)


def sh(args: List[str], cwd: Path, check: bool = True) -> str:
    return subprocess.run(args, cwd=str(cwd), check=check, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def commit_file(repo: Path, rel: str, text: str) -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "change " + rel], repo)


def box(name: str) -> Tuple[Path, FlowDir]:
    """A clone on branch `work`, one commit ahead of main, pushed, with an open PR in the local provider."""
    origin, clone = TMP / (name + "-origin.git"), TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    yml = ("provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n  timeout_secs: 60\n"
           "budget:\n  soft_usd: 15.0\n  hard_usd: 40.0\n")
    (clone / ".claude").mkdir()
    (clone / ".claude" / "flow.yaml").write_text(yml)
    commit_file(clone, KEEP, "k = 1\n")
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    sh(["git", "checkout", "-q", "-b", "work"], clone)
    commit_file(clone, "src/a.py", "a = 1\n")
    sh(["git", "push", "-q", "origin", "work"], clone)
    flow = FlowDir.create(name, 1, "Ticket " + name, clone)
    flow.set("worktree", str(clone))
    flow.set("branch", "work")
    flow.set("base", "main")
    pr = context.build(flow).provider.open_pr("work", "main", "Ticket", "body")
    flow.set("pr", pr.number)
    flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Ticket", "head": gitops.head_sha(clone)})
    return clone, flow


def at(flow: FlowDir, stage: str, status: str) -> None:
    flow.set_flow_state(FlowState(stage=stage, status=status))


def dirty(wt: Path) -> None:
    (wt / HAND).parent.mkdir(parents=True, exist_ok=True)
    (wt / HAND).write_text("h = 1\n")


def stages(runs: List[str], real_ship: bool = False) -> Dict[str, Any]:
    """Stub stages that note each run in `runs`; with real_ship, ship is the real one."""
    def stub(name: str) -> Callable[[Any], StageResult]:
        def run(ctx: Any) -> StageResult:
            runs.append(name)
            if name == "ship" and real_ship:
                return ship.run(ctx)
            return StageResult("done", {"fix_needed": False})
        return run
    return {s: stub(s) for s in ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")}


def refusal(flow: FlowDir, runs: List[str], build: Callable[[FlowDir], Any] = context.build) -> str:
    """The refusal message of `resume --commit`, or "" when it was not refused."""
    try:
        engine.run_flow(flow, COMMIT, stages(runs), build)
    except engine.ResumeRefused as exc:
        return str(exc)
    return ""


def journal(flow: FlowDir) -> str:
    path = flow.path / "journal.md"
    return path.read_text() if path.exists() else ""


def conflicted_merge(clone: Path) -> None:
    commit_file(clone, KEEP, "k = 'work'\n")
    sh(["git", "checkout", "-q", "main"], clone)
    commit_file(clone, KEEP, "k = 'main'\n")
    sh(["git", "checkout", "-q", "work"], clone)
    sh(["git", "merge", "main"], clone, check=False)


def case(name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception:
        h.test_result(name + " ran to the end", False, traceback.format_exc())


# -- commit, re-ship, ask the merge gate again ------------------------------------------------------
def recommit(name: str, label: str, stage: str, status: str) -> None:
    clone, flow = box(name)
    at(flow, stage, status)
    dirty(clone)
    runs: List[str] = []
    engine.run_flow(flow, COMMIT, stages(runs, real_ship=True), context.build)
    shipped = str(flow.data("ship").get("head"))
    h.test_result(label + ": ship runs once and merge does not run", runs == ["ship"], str(runs))
    h.test_result(label + ": the HEAD that ship records contains the file",
                  sh(["git", "show", "%s:%s" % (shipped, HAND)], clone, check=False) == "h = 1",
                  shipped)
    h.test_result(label + ": the status ends at merge_gate", flow.flow_state().status == "merge_gate",
                  str(flow.flow_state()))


def t1() -> None:
    recommit("t1", "T1 merge_gate", "merge_gate", "merge_gate")


def t2() -> None:
    recommit("t2", "T2 running at merge", "merge", "running")


# -- an operation in progress -----------------------------------------------------------------------
def t3() -> None:
    clone, flow = box("t3")
    conflicted_merge(clone)
    at(flow, "implement", "running")
    before = (gitops.head_sha(clone), sh(["git", "rev-parse", "MERGE_HEAD"], clone), flow.flow_state())
    said = engine.resume_refusal(flow, COMMIT, context.build)[0]
    h.test_result("T3 resume_refusal refuses a conflicted merge", "merge is in progress" in str(said), str(said))
    runs: List[str] = []
    message = refusal(flow, runs)
    h.test_result("T3 run_flow refuses a conflicted merge",
                  message.startswith("resume refused:") and "merge is in progress" in message, message)
    after = (gitops.head_sha(clone), sh(["git", "rev-parse", "MERGE_HEAD"], clone, check=False), flow.flow_state())
    h.test_result("T3 HEAD, MERGE_HEAD and the flow state are unchanged and no stage ran",
                  after == before and runs == [], "%s %s" % (after, runs))


def t4() -> None:
    clone, flow = box("t4")
    (clone / KEEP).write_text("k = 'stashed'\n")
    sh(["git", "stash", "push", "-q"], clone)  # a throwaway repo with its own stash stack
    commit_file(clone, KEEP, "k = 'committed'\n")
    sh(["git", "stash", "apply"], clone, check=False)
    assert sh(["git", "diff", "--name-only", "--diff-filter=U"], clone) == KEEP
    at(flow, "implement", "running")
    head = gitops.head_sha(clone)
    runs: List[str] = []
    message = refusal(flow, runs)
    h.test_result("T4 a stash apply conflict is refused as unmerged files", "unmerged files" in message, message)
    h.test_result("T4 HEAD is unchanged", gitops.head_sha(clone) == head)


def t5() -> None:
    clone, flow = box("t5")
    conflicted_merge(clone)
    sh(["git", "checkout", "HEAD", "--", KEEP], clone)
    assert gitops.changed_files(clone) == [] and sh(["git", "rev-parse", "MERGE_HEAD"], clone)
    at(flow, "merge_gate", "merge_gate")
    head = gitops.head_sha(clone)
    runs: List[str] = []
    message = refusal(flow, runs)
    h.test_result("T5 a resolved but uncommitted merge with nothing dirty is refused",
                  "merge is in progress" in message and gitops.head_sha(clone) == head and runs == [],
                  "%r %s" % (message, runs))


def t6() -> None:
    clone, flow = box("t6")
    sh(["git", "checkout", "-q", "main"], clone)
    commit_file(clone, "upstream.txt", "u\n")
    sh(["git", "checkout", "-q", "work"], clone)
    sh(["git", "rebase", "--exec", "false", "main"], clone, check=False)
    assert (clone / ".git" / "rebase-merge").is_dir() or (clone / ".git" / "rebase-apply").is_dir()
    dirty(clone)
    at(flow, "merge_gate", "merge_gate")
    head = gitops.head_sha(clone)
    runs: List[str] = []
    message = refusal(flow, runs)
    h.test_result("T6 a stopped rebase is refused", "rebase is in progress" in message, message)
    h.test_result("T6 HEAD is unchanged and no stage ran", gitops.head_sha(clone) == head and runs == [])


# -- git failures -----------------------------------------------------------------------------------
def t7() -> None:
    clone, flow = box("t7")
    at(flow, "merge_gate", "merge_gate")
    dirty(clone)
    hook = clone / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    head, state = gitops.head_sha(clone), flow.flow_state()
    runs: List[str] = []
    message = refusal(flow, runs)
    h.test_result("T7 a failing pre-commit hook refuses the resume", "could not commit" in message, message)
    h.test_result("T7 HEAD and the status are unchanged and ship did not run",
                  gitops.head_sha(clone) == head and flow.flow_state() == state and runs == [],
                  "%s %s" % (flow.flow_state(), runs))
    hook.unlink()
    engine.run_flow(flow, COMMIT, stages(runs, real_ship=True), context.build)
    h.test_result("T7 a retry commits and re-ships",
                  runs == ["ship"] and sh(["git", "show", "HEAD:" + HAND], clone, check=False) == "h = 1"
                  and flow.flow_state().status == "merge_gate", "%s %s" % (runs, flow.flow_state()))


def t8() -> None:
    clone, flow = box("t8")
    sh(["git", "checkout", "-q", "main"], clone)
    wt = TMP / "t8-wt"
    sh(["git", "worktree", "add", "-q", str(wt), "work"], clone)
    flow.set("worktree", str(wt))
    at(flow, "merge_gate", "merge_gate")
    dirty(wt)
    tip = sh(["git", "rev-parse", "work"], clone)
    (wt / ".git").write_text("gitdir: %s\n" % (TMP / "nowhere"))
    runs: List[str] = []
    message = refusal(flow, runs)
    h.test_result("T8 an unreadable worktree is refused", "git could not say" in message, message)
    h.test_result("T8 no commit was made and no stage ran",
                  sh(["git", "rev-parse", "work"], clone) == tip and runs == [], str(runs))


# -- statuses and PRs where --commit does not apply -------------------------------------------------
def t9() -> None:
    for name, stage, status in (("t9done", "done", "done"), ("t9impl", "implement", "waiting_human"),
                                ("t9merge", "merge", "waiting_human")):
        clone, flow = box(name)
        at(flow, stage, status)
        dirty(clone)
        head = gitops.head_sha(clone)
        runs: List[str] = []
        message = refusal(flow, runs)
        h.test_result("T9 %s at %s is refused and HEAD does not move" % (status, stage),
                      "applies only to a stopped flow" in message and gitops.head_sha(clone) == head and runs == [],
                      "%r %s" % (message, runs))


class PrState:
    """The real provider with pr_state replaced: it returns `answer`, or raises when answer is None."""

    def __init__(self, real: Any, answer: Optional[str]) -> None:
        self.real, self.answer = real, answer

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)

    def pr_state(self, number: int) -> str:
        if self.answer is None:
            raise ProviderError("provider is down")
        return self.answer


def t10() -> None:
    for i, (stage, status) in enumerate((("merge", "running"), ("merge_gate", "merge_gate"))):
        for answer in ("merged", None):
            clone, flow = box("t10-%d-%s" % (i, answer or "raises"))
            at(flow, stage, status)
            dirty(clone)
            head = gitops.head_sha(clone)

            def build(f: FlowDir, answer: Optional[str] = answer) -> Any:
                ctx = context.build(f)
                return dataclasses.replace(ctx, provider=PrState(ctx.provider, answer))

            runs: List[str] = []
            message = refusal(flow, runs, build)
            want = "is already merged" if answer else "resume refused:"
            h.test_result("T10 %s, pr_state %s: refused, HEAD unchanged, ship not run" % (status, answer or "raises"),
                          want in message and gitops.head_sha(clone) == head and runs == [],
                          "%r %s" % (message, runs))


# -- agents of a running flow -----------------------------------------------------------------------
def start_agent(flow: FlowDir) -> "subprocess.Popen[bytes]":
    from scripts.flow3 import agents  # does not exist until the change is built
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    # reap as soon as it dies, so a killed agent does not linger as a zombie of this test process
    threading.Thread(target=proc.wait, daemon=True).start()
    try:
        agents.record(flow.path / "agents", proc.pid, "implementer", "u1")
    except Exception:
        proc.kill()
        raise
    return proc


def t14() -> None:
    clone, flow = box("t14")
    at(flow, "implement", "running")
    dirty(clone)
    proc = start_agent(flow)
    try:
        marker = TMP / "t14-agent-alive-at-commit"
        hook = clone / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nif kill -0 %d 2>/dev/null; then touch '%s'; fi\nexit 0\n" % (proc.pid, marker))
        hook.chmod(0o755)
        runs: List[str] = []
        engine.run_flow(flow, COMMIT, stages(runs), context.build)
        h.test_result("T14 the agent was stopped before the commit",
                      proc.poll() is not None and not marker.exists(), "poll=%s" % proc.poll())
        h.test_result("T14 the stop is journaled", "Stopped agent" in journal(flow), journal(flow))
        h.test_result("T14 the change is committed and implement runs again",
                      sh(["git", "show", "HEAD:" + HAND], clone, check=False) == "h = 1" and "implement" in runs,
                      str(runs))
    finally:
        if proc.poll() is None:
            proc.kill()


def t15() -> None:
    from scripts.flow3 import agents
    clone, flow = box("t15")
    at(flow, "implement", "running")
    dirty(clone)
    proc = start_agent(flow)
    real = agents.stop_all
    agents.stop_all = lambda agents_dir, grace=5.0: ([], ["pid %d would not stop" % proc.pid])
    try:
        head, state = gitops.head_sha(clone), flow.flow_state()
        runs: List[str] = []
        message = refusal(flow, runs)
        h.test_result("T15 a failed agent stop refuses the resume", "could not stop an agent" in message, message)
        h.test_result("T15 HEAD and the flow state are unchanged and no stage ran",
                      gitops.head_sha(clone) == head and flow.flow_state() == state and runs == [],
                      "%s %s" % (flow.flow_state(), runs))
    finally:
        agents.stop_all = real
        proc.kill()


def t16() -> None:
    # A dead driver's agent may have edited a spec test: a running flow must refuse to commit it, and name only that file.
    spec = "tests/test_spec_guard.py"
    clone, flow = box("t16")
    at(flow, "implement", "running")
    flow.set("protected", [spec])
    dirty(clone)
    (clone / spec).parent.mkdir(parents=True, exist_ok=True)
    (clone / spec).write_text("assert True\n")
    head, state = gitops.head_sha(clone), flow.flow_state()
    runs: List[str] = []
    message = refusal(flow, runs)
    h.test_result("T16 a running flow refuses when a protected file is dirty alongside src/hand.py",
                  message.startswith("resume refused:") and spec in message and HAND not in message, message)
    h.test_result("T16 HEAD and the flow state are unchanged and no stage ran",
                  gitops.head_sha(clone) == head and flow.flow_state() == state and runs == [],
                  "%s %s" % (flow.flow_state(), runs))


for label, fn in (("T1", t1), ("T2", t2), ("T3", t3), ("T4", t4), ("T5", t5), ("T6", t6), ("T7", t7),
                  ("T8", t8), ("T9", t9), ("T10", t10), ("T14", t14), ("T15", t15), ("T16", t16)):
    case(label, fn)

h.summarize_and_exit()
