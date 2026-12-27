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

    issues.edit_issue_body(1, bodies[0] + "- [ ] Never seen\n")
    (origin / "flow3" / "issues" / "1.md").rename(TMP / "1.md.away")
    before = hs.load(parked)
    rc, out = step("sync", 1)
    check("T23 sync fails on an unreadable issue and changes nothing", rc != 0 and hs.load(parked) == before, out)
    rc, out = step("list", 1)
    check("T23 list still prints the stored steps",
          all(s.text in out for s in before.steps) and hs.load(parked) == before and not runs, out)


for test in (t21_done, t21_together, t22_claude_session, t23_ticket_changes):
    try:
        test()
    except Exception as exc:  # report a crash as a failure and still run the others
        check(test.__name__ + " raised", False, repr(exc))

h.summarize_and_exit()
