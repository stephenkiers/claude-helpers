#!/usr/bin/env python3
"""Tests for `flow3 step`: recording a step, who may record it, and re-reading the ticket."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-cli-steps-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
for name in ("CLAUDECODE", "FLOW3_ROLE"):  # the suite may itself run inside a Claude session
    os.environ.pop(name, None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import cli, context, detach, engine, human_steps as hs, provider  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402

h = Harness("flow3 cli: human steps")
NOW = "2026-12-26T10:00:00+00:00"
RESULT = "proj-alpha-123456"
runs = []  # every run a step command starts, detached or in the foreground
# A live pid, so a command that looks at the launched driver sees it still starting.
detach.launch_detached = lambda args, log: runs.append(list(args)) or os.getpid()


def stage(flow):
    runs.append(flow.name)
    return StageResult("needs_human")


def check(name, cond, detail=""):
    h.test_result(name, bool(cond), str(detail))


def invoke(*argv):
    return cli.main(["step"] + [str(a) for a in argv], stages={"worktree": stage}, build_ctx=context.build)


def step(*argv, stdin=""):
    """Run `flow3 step ...`; returns (exit code, everything it printed)."""
    out, old = io.StringIO(), sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = invoke(*argv)
    finally:
        sys.stdin = old
    return rc, out.getvalue()


@contextlib.contextmanager
def env(name, value):
    os.environ[name] = value
    try:
        yield
    finally:
        os.environ.pop(name, None)


def body_of(*lines):
    return "Wire up payments.\n\n## Human steps\n" + "".join("- [ ] %s\n" % line for line in lines)


def new_flow(number, *lines):
    flow = FlowDir.create("repo-h", number, "Errand ticket", TMP / "repo-h")
    hs.sync(flow, provider.Issue(number=number, title="Errand ticket", body=body_of(*lines), state="open",
                                 depends_on=()))
    return flow, [s.id for s in hs.load(flow).steps]


def park(flow):
    """Stop the flow at the before-build steps gate, as the worktree stage does."""
    def gate(f):
        return StageResult("needs_human" if hs.enter_gate(f, "before_build") else "done")

    engine.run_flow(flow, Event("start"), {"worktree": gate}, lambda f: f)


def statuses(flow):
    return [s.status for s in hs.load(flow).steps]


def t21_done():
    flow, ids = new_flow(11, "Create the project\n  Bring back: the project ID", "Register the domain",
                         "Sign the form")
    park(flow)
    runs.clear()
    rc1, out1 = step("done", 11, ids[0], stdin=RESULT + "\n")
    rc2, out2 = step("done", 11, ids[1])
    check("T21 two of three start no run", (rc1, rc2) == (0, 0) and not runs, "%s %s %s" % (out1, out2, runs))
    check("T21 the result is read from stdin", (hs.load(flow).steps[0].result or "").strip() == RESULT,
          hs.load(flow).steps[0])
    rc3, out3 = step("done", 11, ids[2])
    check("T21 the third starts exactly one run", rc3 == 0 and len(runs) == 1, "%s %s" % (out3, runs))
    listed = step("list", 11)[1]
    check("T21 output never repeats the result", RESULT not in out1 + out2 + out3 + listed, out1 + listed)


def t21_together():
    for number in range(12, 17):  # a few rounds, so a race has a chance to show
        flow, ids = new_flow(number, "a", "b", "c")
        park(flow)
        step("done", number, ids[0])
        runs.clear()
        barrier, codes = threading.Barrier(2), []

        def finish(step_id):
            barrier.wait(timeout=10)
            codes.append(invoke("done", number, step_id))

        threads = [threading.Thread(target=finish, args=(i,)) for i in ids[1:]]
        out, old = io.StringIO(), sys.stdin
        sys.stdin = io.StringIO("")
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=60)
        finally:
            sys.stdin = old
        check("T21 two commands together start exactly one run (%d)" % number,
              codes == [0, 0] and len(runs) == 1 and statuses(flow) == ["done"] * 3,
              "%s %s %s" % (codes, runs, out.getvalue()))


def t22_claude_session():
    flow, ids = new_flow(21, "Sign the form", "Create the project\n  Bring back: the project ID", "Call them")
    with env("CLAUDECODE", "1"):
        rc, out = step("done", 21, ids[0])
        check("T22 done without --confirmed refuses", rc != 0 and out.strip() and statuses(flow)[0] == "open", out)
        rc, out = step("done", 21, ids[0], "--confirmed")
        first = hs.load(flow).steps[0]
        check("T22 confirmed done is saved as claude_session",
              rc == 0 and (first.status, first.via) == ("done", "claude_session"), "%s %s" % (out, first))
        rc, out = step("done", 21, ids[1], "--confirmed")
        check("T22 a result is still required", rc != 0 and statuses(flow)[1] == "open", out)
        before = hs.load(flow)
        for argv in (("drop", 21, ids[2], "--reason", "why"), ("reopen", 21, ids[0])):
            rc, out = step(*argv, "--confirmed")
            check("T22 claude session cannot %s" % argv[0], rc != 0 and hs.load(flow) == before, out)
        hs.propose(flow, [], preselect_build=False, text_sha="sha-1")
        before = hs.load(flow)
        rc, out = step("confirm", 21, "--build", "build", "--confirmed")
        check("T22 claude session cannot confirm", rc != 0 and hs.load(flow) == before, out)
    rc, out = step("confirm", 21, "--build", "build")
    check("T22 a person can confirm", rc == 0 and hs.load(flow).build == "build", out)

    with env("FLOW3_ROLE", "plan"):
        before = hs.load(flow)
        for argv in (("done", 21, ids[2]), ("drop", 21, ids[2], "--reason", "why"), ("reopen", 21, ids[0]),
                     ("confirm", 21, "--build", "build")):
            if argv[0] == "confirm":
                hs.propose(flow, [], preselect_build=False, text_sha="sha-2")
                before = hs.load(flow)
            rc, out = step(*argv, "--confirmed")
            check("T22 a flow3 role cannot %s" % argv[0], rc != 0 and hs.load(flow) == before, out)


def t23_ticket_changes():
    origin, clone = TMP / "origin.git", TMP / "steps"
    fresh_repo(TMP, origin, clone, {".claude/flow.yaml": "provider: local\ncheck:\n  full: 'true'\n"},
               set_head=True)
    issues = provider.local_for(clone)
    bodies = [body_of("Create the project", "Register the domain"),
              body_of("Turn on billing (before merge)", "Sign the form (before merge)"), "Wire up payments."]
    flows = []
    for body in bodies:
        number = issues.create_issue("Errand ticket", body)
        flow = FlowDir.create("steps", number, "Errand ticket", clone)
        hs.sync(flow, issues.get_issue(number))
        flows.append(flow)
    parked, gated, bare = flows
    hs.complete(parked, hs.load(parked).steps[0].id, None, now=NOW)
    park(parked)
    hs.complete(gated, hs.load(gated).steps[0].id, None, now=NOW)
    for flow in (gated, bare):
        flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
    runs.clear()

    for label, number, flow, body in (("parked", 1, parked, bodies[0]), ("merge gate", 2, gated, bodies[1]),
                                      ("merge gate with no steps", 3, bare, bodies[2] + "\n\n## Human steps\n")):
        old = [(s.text, s.status) for s in hs.load(flow).steps]
        for command, added in (("list", "Order the card"), ("sync", "Book the call")):
            body = body.rstrip("\n") + "\n- [ ] %s (before merge)\n" % added
            issues.edit_issue_body(number, body)
            rc, out = step(command, number)
            old.append((added, "open"))
            got = [(s.text, s.status) for s in hs.load(flow).steps]
            check("T23 %s: step %s adds the new step, done stays done" % (label, command),
                  rc == 0 and got == old, "%s %s" % (got, out))
    check("T23 no run starts", not runs, runs)

    issues.edit_issue_body(2, body_of("Turn on billing (before merge)", "Sign the form (before merge)",
                                      "Order the card (before merge)", "Book the call (before merge)",
                                      "Added after the list"))
    stored = hs.load(gated)
    rc, out = step("list", 2, "--no-refresh")
    check("T23 list --no-refresh reads no issue and changes nothing",
          rc == 0 and hs.load(gated) == stored and "Added after the list" not in out, out)
    rc, out = step("list", 2)
    check("T23 plain list still refreshes", "Added after the list" in out, out)

    issues.edit_issue_body(1, bodies[0] + "- [ ] Never seen\n")
    (origin / "flow3" / "issues" / "1.md").rename(TMP / "1.md.away")
    before = hs.load(parked)
    rc, out = step("sync", 1)
    check("T23 sync fails on an unreadable issue and changes nothing", rc != 0 and hs.load(parked) == before, out)
    rc, out = step("list", 1)
    check("T23 list still prints the stored steps",
          all(s.text in out for s in before.steps) and hs.load(parked) == before and not runs, out)


class _Pipe(io.StringIO):
    """A stdin that remembers whether anything read it, and can pose as a terminal."""

    def __init__(self, text="", tty=False):
        super().__init__(text)
        self.tty, self.reads = tty, 0

    def isatty(self):
        return self.tty

    def read(self, *args):
        self.reads += 1
        return super().read(*args)

    def readline(self, *args):
        self.reads += 1
        return super().readline(*args)


def step_with(stdin, *argv):
    out, old = io.StringIO(), sys.stdin
    sys.stdin = stdin
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = invoke(*argv)
    finally:
        sys.stdin = old
    return rc, out.getvalue()


def journal_of(flow):
    path = flow.path / "journal.md"
    return path.read_text() if path.exists() else ""


def t24_repeat_lock_and_output():
    flow, ids = new_flow(31, "Create the project\n  Bring back: the project ID", "Pay (before merge)\n  Bring back: the receipt")
    park(flow)
    runs.clear()
    rc, out = step("done", 31, ids[0], stdin=RESULT + "\n")
    check("T24 done prints where the result goes", rc == 0 and hs.RESULT_SCOPE in out, out)
    journal = journal_of(flow)
    check("T24 the journal names the step and who, never the result",
          "Human step %s done by a person" % ids[0] in journal and RESULT not in journal, journal)
    check("T24 no event holds the result", RESULT not in (flow.path / "events.jsonl").read_text())

    pipe = _Pipe("a corrected result\n")
    rc, out = step_with(pipe, "done", 31, ids[0])
    check("T24 a repeated done is refused, with the reopen hint", rc != 0 and "already done" in out and "reopen" in out, out)
    check("T24 it decided before reading stdin", pipe.reads == 0, pipe.reads)
    check("T24 the first result is kept", (hs.load(flow).steps[0].result or "").strip() == RESULT)
    rc, out = step("reopen", 31, ids[0])
    check("T24 reopen is journaled", rc == 0 and "Human step %s reopened" % ids[0] in journal_of(flow), out)
    rc, out = step("done", 31, ids[0], stdin="the corrected result\n")
    check("T24 reopen then done replaces it", rc == 0 and "corrected" in (hs.load(flow).steps[0].result or ""), out)

    pipe = _Pipe("receipt-7777777\n")
    rc, out = step_with(pipe, "done", 31, ids[1])
    check("T24 a before-merge step is refused before the build", rc != 0 and hs.LOCKED_MESSAGE in out, out)
    check("T24 the lock decided before reading stdin", pipe.reads == 0 and hs.load(flow).steps[1].status == "open")
    rc, out = step("drop", 31, ids[1], "--reason", "paid another way")
    check("T24 a locked step can be dropped", rc == 0 and hs.load(flow).steps[1].status == "dropped", out)
    check("T24 the drop is journaled with the reason", "dropped by a person: paid another way" in journal_of(flow))

    flow, ids = new_flow(32, "Create the project\n  Bring back: the project ID")
    hs.propose(flow, [], preselect_build=False, text_sha="sha-s")
    hs.confirm(flow, [], "steps_only")
    rc, out = step("done", 32, ids[0], stdin=RESULT + "\n")
    check("T24 a steps-only ticket says nothing will use the result",
          rc == 0 and hs.RESULT_SCOPE_STEPS_ONLY in out and hs.RESULT_SCOPE not in out, out)


def t25_terminal_paste_and_text():
    flow, ids = new_flow(33, "Create the project\n  Bring back: the project ID")
    park(flow)
    pipe = _Pipe("line one\n\nline three\n", tty=True)
    rc, out = step_with(pipe, "done", 33, ids[0])
    check("T25 a terminal paste ends at end of input, keeping a blank line",
          rc == 0 and hs.load(flow).steps[0].result == "line one\n\nline three", (out, hs.load(flow).steps[0].result))
    check("T25 the prompt says where it goes", hs.RESULT_SCOPE in out and "Ctrl-D" in out, out)

    flow, ids = new_flow(34, "Create it\n  Bring back: the ID")
    park(flow)
    rc, out = step_with(_Pipe("\n\n", tty=True), "done", 34, ids[0])
    check("T25 an empty terminal paste marks nothing", rc != 0 and statuses(flow) == ["open"], out)

    flow, ids = new_flow(35, "Open the \x1b[31mred\x1b[0m door")
    stored_text = hs.load(flow).steps[0].text
    rc, out = step("list", 35)
    check("T25 control characters in a step never reach the terminal",
          "\x1b" in stored_text and "\x1b" not in out and "red" in out, repr((stored_text, out)))

    flow = FlowDir.create("repo-h", 36, "Errand ticket", TMP / "repo-h")
    hs.sync(flow, provider.Issue(number=36, title="Errand ticket", body="x\n\n## Human steps\njust some words\n",
                                 state="open", depends_on=()))
    rc, out = step("list", 36, "--no-refresh")
    check("T25 notes print even when there are no steps", "Note:" in out and "just some words" in out, out)

    with env("CLAUDECODE", "1"):
        flow, ids = new_flow(37, "Sign the form")
        rc, out = step("done", 37, ids[0])
        check("T25 a Claude session is told to ask the user first", rc != 0 and "Ask the user" in out, out)
        rc, out = step("drop", 37, ids[0], "--reason", "why")
        check("T25 and is not offered --confirmed for drop", rc != 0 and "--confirmed" not in out, out)
    rc, out = step("done", 37, "nope")
    check("T25 an unknown step names the list command", rc != 0 and "step list" in out, out)


for test in (t21_done, t21_together, t22_claude_session, t23_ticket_changes, t24_repeat_lock_and_output,
             t25_terminal_paste_and_text):
    try:
        test()
    except Exception as exc:  # report a crash as a failure and still run the others
        check(test.__name__ + " raised", False, repr(exc))

h.summarize_and_exit()
