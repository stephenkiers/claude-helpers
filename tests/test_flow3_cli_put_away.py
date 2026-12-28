#!/usr/bin/env python3
"""`flow3 abandon` on any flow that has no live driver: what is refused, what is asked and what is kept."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import itertools
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-put-away-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
for name in ("CLAUDECODE", "FLOW3_ROLE"):  # the suite may itself run inside a Claude session
    os.environ.pop(name, None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import agents, cli, detach, human_steps as hs, provider, put_away, signoff, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

h = Harness("flow3 cli: put away")
REPO = "repo-p"
NUMBERS = itertools.count(100)
launched = []
detach.launch_detached = lambda args, log: launched.append(list(args)) or os.getpid()


def check(name, cond, detail=""):
    h.test_result(name, bool(cond), str(detail))


def add_event(flow, secs_ago):
    ts = (datetime.now(timezone.utc) - timedelta(seconds=secs_ago)).isoformat()
    (flow.path / "events.jsonl").write_text(json.dumps({"ts": ts, "kind": "stage_start", "stage": "implement"}) + "\n")


def ask(flow, text):
    card = {"id": "q1", "status": "open", "kind": "detail", "decision": text, "options": []}
    (flow.path / "questions.json").write_text(json.dumps(
        {"stage": "plan", "created": "2026-12-01T00:00:00+00:00", "status": "open", "cards": [card], "auto": {}}))


def set_status(flow, status):
    stage = {"merge_gate": "merge_gate", "done": "done"}.get(status, "implement")
    stop = make_stop("human", "taken over", stage, "resume") if status == "stopped" else None
    flow.set_flow_state(FlowState(stage=stage, status=status, stop=stop))


def new_flow(status, *steps, age=3600):
    """A flow in this status, with its registry row; a running one is dead (last event `age` seconds ago)."""
    n = next(NUMBERS)
    flow = FlowDir.create(REPO, n, "Ticket", TMP / "no-root")
    set_status(flow, status)
    add_event(flow, age)
    if steps:
        body = "Work.\n\n## Human steps\n" + "".join("- [ ] %s\n" % s for s in steps)
        hs.sync(flow, provider.Issue(number=n, title="Ticket", body=body, state="open", depends_on=()))
    return flow, n


class Input(io.StringIO):
    """stdin that can claim to be a terminal, and runs `on_read` while the prompt waits."""

    def __init__(self, text, tty, on_read):
        super().__init__(text)
        self.tty, self.on_read = tty, on_read

    def isatty(self):
        return self.tty

    def readline(self, *args):
        if self.on_read:
            self.on_read()
        return super().readline(*args)


class Output(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self.tty = tty

    def isatty(self):
        return self.tty


def abandon(n, *flags, stdin="", tty=False, on_read=None):
    out, old = Output(tty), sys.stdin
    sys.stdin = Input(stdin, tty, on_read)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = cli.main(["abandon", str(n), "--repo", REPO] + list(flags), stages={})
    except SystemExit as exc:
        rc = exc.code
    finally:
        sys.stdin = old
    return rc, out.getvalue()


def moved(flow):
    return list((TMP / "home" / "_abandoned" / REPO).glob(flow.name + "-*"))


def stayed(flow):
    return flow.path.exists() and not moved(flow)


def put_away_ok(flow, rc):
    return rc == 0 and not flow.path.exists() and len(moved(flow)) == 1


def row_state(n):
    return next(r["state"] for r in tickets.load(REPO) if r["issue"] == n)


def statuses(path):
    return [s.status for s in hs.load(FlowDir(path)).steps]


# ---- T1: waiting, merge gate and dead flows go with --yes ----------------------------------------
for status in ("waiting_human", "merge_gate", "running"):
    flow, n = new_flow(status)
    if status == "waiting_human":
        ask(flow, "Which store?")
    rc, out = abandon(n, "--yes")
    check("T1 %s is put away and its row removed" % status,
          put_away_ok(flow, rc) and row_state(n) == "removed", out)

# ---- T2: a held lock or a starting driver refuses; a stale launch marker does not ----------------
for status in ("stopped", "waiting_human", "merge_gate", "running"):
    flow, n = new_flow(status)
    with nonblocking_flock(flow.path / ".run.lock"):
        rc, out = abandon(n, "--yes")
    check("T2 %s with a held run lock is refused" % status, rc != 0 and stayed(flow), out)
    for label, pid, age, refused in (("a starting driver", os.getpid(), 0, True), ("a dead pid", 99999999, 0, False),
                                     ("an expired marker", os.getpid(), 1000, False)):
        flow, n = new_flow(status)
        (flow.path / ".launch.json").write_text(json.dumps({"pid": pid, "ts": time.time() - age}))
        rc, out = abandon(n, "--yes")
        check("T2 %s with %s" % (status, label),
              (rc == 1 and stayed(flow)) if refused else put_away_ok(flow, rc), out)

# ---- T3: a recently active running flow and a done flow are refused ------------------------------
for label, status, age in (("running inside the grace", "running", 200), ("done", "done", 3600)):
    flow, n = new_flow(status, age=age)
    rc, out = abandon(n, "--yes")
    check("T3 %s is refused" % label, rc == 1 and stayed(flow), out)

# ---- T4: no --yes and no TTY ---------------------------------------------------------------------
for status in ("waiting_human", "merge_gate", "running"):
    flow, n = new_flow(status)
    ask(flow, "Which store?")
    flow.set("pr", 4711)
    rc, out = abandon(n, stdin="y\n")
    check("T4 %s shows the question and PR, names --yes and moves nothing" % status,
          rc == 1 and stayed(flow) and "Which store?" in out and "4711" in out and "abandon %d" % n in out
          and "--yes" in out, out)
flow, n = new_flow("stopped")
rc, out = abandon(n)
check("T4 a stopped flow needs no --yes", put_away_ok(flow, rc), out)

# ---- T5: the prompt on a TTY ---------------------------------------------------------------------
for label, answer, goes in (("an empty answer", "\n", False), ("EOF", "", False), ("y", "y\n", True)):
    flow, n = new_flow("waiting_human")
    ask(flow, "Which store?")
    free = []

    def probe(flow=flow):
        for lock in (".run.lock", ".run-anyway.lock"):
            with nonblocking_flock(flow.path / lock):  # raises LockHeld if the prompt holds it
                free.append(lock)

    rc, out = abandon(n, stdin=answer, tty=True, on_read=probe)
    check("T5 %s" % label, put_away_ok(flow, rc) if goes else (rc == 1 and stayed(flow)), out)
    check("T5 %s: no lock is held at the prompt" % label, len(free) >= 2, out)

# ---- T6: the ticket changed since it was looked at -----------------------------------------------
flow, n = new_flow("waiting_human")
ask(flow, "Which store?")
token = put_away.summary(flow)["token"]
ask(flow, "Which queue?")
rc, out = abandon(n, "--yes", "--expect", token)
check("T6 a stale --expect token is refused", rc == 1 and stayed(flow) and put_away.CHANGED_TEXT in out, out)
rc, out = abandon(n, "--yes", "--expect", put_away.summary(flow)["token"])
check("T6 a current --expect token is accepted", put_away_ok(flow, rc), out)
for label, change in (("question", lambda f: ask(f, "Which queue?")), ("PR", lambda f: f.set("pr", 9)),
                      ("status", lambda f: set_status(f, "merge_gate"))):
    flow, n = new_flow("waiting_human")
    ask(flow, "Which store?")
    rc, out = abandon(n, stdin="y\n", tty=True, on_read=lambda: change(flow))
    check("T6 a %s changed after the summary is refused" % label,
          rc == 1 and stayed(flow) and put_away.CHANGED_TEXT in out, out)

# ---- T7: unsigned follow-ups ---------------------------------------------------------------------
for status in ("waiting_human", "merge_gate", "running"):
    flow, n = new_flow(status)
    flow.set_data(signoff.KEY, {"items": [{"id": "f1", "status": "pending", "title": "A follow-up",
                                           "source": "review", "severity": "high"}]})
    rc, out = abandon(n, "--yes")
    check("T7 %s with an unsigned follow-up is refused" % status, rc == 1 and stayed(flow), out)

# ---- T8: open human steps on a flow that is not stopped ------------------------------------------
flow, n = new_flow("waiting_human", "Sign the form", "Call the bank")
launched.clear()
rc, out = abandon(n, "--yes")
check("T8 --yes alone is refused and lists the steps",
      rc == 1 and stayed(flow) and "Sign the form" in out and "Call the bank" in out, out)
os.environ["CLAUDECODE"] = "1"
rc, out = abandon(n, "--yes", "--drop-steps")
os.environ.pop("CLAUDECODE")
check("T8 a Claude session cannot drop steps",
      rc == 1 and stayed(flow) and statuses(flow.path) == ["open", "open"], out)
rc, out = abandon(n, "--yes", "--drop-steps")
check("T8 --drop-steps puts it away", put_away_ok(flow, rc), out)
dropped = hs.load(FlowDir(moved(flow)[0])).steps if moved(flow) else ()
check("T8 every open step is dropped with a reason, and no driver starts",
      [s.status for s in dropped] == ["dropped"] * 2 and all(s.reason for s in dropped) and not launched,
      (dropped, launched))
flow, n = new_flow("waiting_human")
hs.propose(flow, [{"do": "Register the domain"}], preselect_build=False, text_sha="abc")
rc, out = abandon(n, "--yes")
check("T8 a waiting steps panel refuses --yes alone", rc == 1 and stayed(flow), out)
rc, out = abandon(n, "--yes", "--drop-steps")
check("T8 --drop-steps puts a waiting panel away", put_away_ok(flow, rc), out)


# ---- T9: leftover agents of a dead flow ----------------------------------------------------------
def t9_leftover_agents():
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True).start()  # reap it, so a stopped group reads as gone
    real_killpg = os.killpg

    def cannot_signal(pgid, sig):
        if sig:
            raise PermissionError("not allowed")
        real_killpg(pgid, sig)

    def dead_flow(role):
        flow, n = new_flow("running")
        agents.record(flow.path / "agents", proc.pid, role, "leftover")
        return flow, n

    try:
        flow, n = dead_flow("merge")
        rc, out = abandon(n, "--yes")
        check("T9 a live merge command refuses", rc == 1 and stayed(flow) and proc.poll() is None, out)
        flow, n = dead_flow("implementer")
        record = flow.path / "agents" / ("%d.json" % proc.pid)
        record.write_text(json.dumps(dict(json.loads(record.read_text()), started="")))
        rc, out = abandon(n, "--yes")
        check("T9 an unverified agent refuses", rc == 1 and stayed(flow) and proc.poll() is None, out)
        flow, n = dead_flow("implementer")
        os.killpg = cannot_signal
        try:
            rc, out = abandon(n, "--yes")
        finally:
            os.killpg = real_killpg
        check("T9 an agent that cannot be stopped refuses", rc == 1 and stayed(flow), out)
        rc, out = abandon(n, "--yes")
        time.sleep(0.2)
        check("T9 a verified leftover is stopped and the flow moved",
              put_away_ok(flow, rc) and proc.poll() is not None, out)
    finally:
        if proc.poll() is None:
            proc.kill()


t9_leftover_agents()

# ---- T10: what is known is reported, what cannot be read is said so ------------------------------
flow, n = new_flow("merge_gate")
flow.set_data("ship", {"pr": 4712})
info = put_away.summary(flow)
text = put_away.lines(info)
check("T10 a PR known only from ship is reported as staying open",
      info["pr"] == 4712 and any("4712" in line and "open" in line.lower() for line in text), text)
flow, n = new_flow("stopped")
flow.set_data(hs.KEY, {"steps": "nonsense"})
info = put_away.summary(flow)
text = put_away.lines(info)
check("T10 a corrupt steps record reads as could not be read",
      "steps" in info["unknown"] and any("could not be read" in line.lower() for line in text), (info, text))

# ---- T11: a stopped flow with open steps ---------------------------------------------------------
flow, n = new_flow("stopped", "Sign the form")
rc, out = abandon(n)
check("T11 it goes without a flag and its open steps are listed",
      put_away_ok(flow, rc) and "Sign the form" in out, out)

# ---- T12: the registry row cannot be marked ------------------------------------------------------
flow, n = new_flow("waiting_human", "Sign the form")
real_remove = tickets.remove


def broken_remove(*args):
    raise RuntimeError("registry is broken")


tickets.remove = broken_remove
try:
    rc, out = abandon(n, "--yes", "--drop-steps")
finally:
    tickets.remove = real_remove
check("T12 the flow is moved back with its steps still open",
      rc == 1 and stayed(flow) and statuses(flow.path) == ["open"], out)

h.summarize_and_exit()
