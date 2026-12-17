#!/usr/bin/env python3
"""T4: `flow3 startup` and `flow3 shutdown --cancel` move the record to starting and resume nothing."""
import contextlib
import io
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-shutdown-restore-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from scripts.flow3 import cli, detach, hold, shutdown  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

h = Harness("flow3 cli shutdown restore")
REPO = "proj"
WAITING, HELD, GONE = 5101, 5102, 5103  # GONE is recorded but its flow no longer exists
CONTROL = TMP / "tower" / REPO / "control.json"

launched = []
detach.launch_detached = lambda args, log: launched.append(list(args)) or 4242


class Gateway:
    def __init__(self, dry_run):
        self.dry_run = dry_run


def parked(issue):
    flow = FlowDir.create(REPO, issue, "Flow %d" % issue, TMP)
    stop = make_stop("held", "shutting down", "worktree", "flow3 resume %d" % issue)
    flow.set_flow_state(FlowState(stage="worktree", status="stopped", stop=stop))
    return flow


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            cli.main(argv, stages=flow3_fake_stages.REGISTRY)
        except SystemExit:  # argparse rejects an unknown command this way
            pass
    return out.getvalue() + err.getvalue()


def lines_with(out, issue):
    return [line for line in out.splitlines() if re.search(r"\b%d\b" % issue, line)]


def auto_command(out, issue):
    return any("resume" in line and "--auto" in line for line in lines_with(out, issue))


flows = [parked(WAITING), parked(HELD)]
hold.place(REPO, "ticket", HELD, reason="freeze", placed_by="human")
CONTROL.parent.mkdir(parents=True)
CONTROL.write_text(json.dumps({"paused": True, "repo_root": str(TMP)}))

for argv in (["startup"], ["shutdown", "--cancel"]):
    for tower in ("absent", "dry run", "live"):
        label = "%s, Tower %s: " % (" ".join(argv), tower)
        shutdown.clear()
        shutdown.begin([REPO])
        for flow, issue in zip(flows + [None], (WAITING, HELD, GONE)):
            shutdown.add_pending(REPO, issue, flow.name if flow else "%d-gone" % issue)

        orch = None
        if tower != "absent":
            orch = Orchestrator(REPO, TMP, Gateway(tower == "dry run"))
            orch.acquire()
        try:
            out = call(argv)
        finally:
            if orch:
                orch.release()

        rec = shutdown.load()
        h.test_result(label + "the record moves to starting", rec is not None and rec.phase == "starting", out)
        statuses = {e.issue: e.status for e in rec.entries} if rec else {}
        h.test_result(label + "nothing is resumed",
                      statuses.get(WAITING) == "pending" and not launched
                      and all(f.flow_state().status == "stopped" for f in flows), "%s %s" % (statuses, launched))
        h.test_result(label + "the human-held flow is reported as held",
                      any(re.search(r"\b(held|hold)\b", line, re.IGNORECASE) for line in lines_with(out, HELD)), out)
        h.test_result(label + "the unresumable flow is reported", bool(lines_with(out, GONE)), out)
        h.test_result(label + "pause settings are kept",
                      json.loads(CONTROL.read_text())["paused"] is True
                      and rec is not None and list(rec.paused_repos) == [REPO]
                      and len(hold.active(REPO)) == 1, out)
        if tower == "live":
            h.test_result(label + "no --auto commands are offered", "--auto" not in out, out)
        else:
            h.test_result(label + "warns with an --auto command for the waiting flow only",
                          auto_command(out, WAITING) and not auto_command(out, HELD)
                          and not auto_command(out, GONE), out)

h.summarize_and_exit()
