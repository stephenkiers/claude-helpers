#!/usr/bin/env python3
"""T5: `flow3 startup` lists driverless running flows, records them only with --recover, and Tower resumes them."""
import contextlib
import io
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-shutdown-recover-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from scripts.flow3 import cli, detach, shutdown  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower.flow3cli import Gateway  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

h = Harness("flow3 cli shutdown recover")
REPO = "proj"
ISSUES = (6101, 6102)

launched = []
detach.launch_detached = lambda args, log: launched.append(list(args)) or 4242


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            cli.main(argv, stages=flow3_fake_stages.REGISTRY)
        except SystemExit:  # argparse rejects an unknown command this way
            pass
    return out.getvalue() + err.getvalue()


def statuses():
    rec = shutdown.load()
    return {e.issue: e.status for e in rec.entries} if rec else {}


for issue in ISSUES:  # marked running, with no run lock and no launch marker: the driver is gone
    flow = FlowDir.create(REPO, issue, "Flow %d" % issue, TMP)
    flow.set_flow_state(FlowState(stage="worktree", status="running"))
pending = {issue: "pending" for issue in ISSUES}

out = call(["startup"])
h.test_result("startup lists each driverless running flow",
              all(re.search(r"\b%d\b" % issue, out) for issue in ISSUES), out)
h.test_result("startup without --recover records none of them", statuses() == {}, "%s %s" % (statuses(), out))

out = call(["startup", "--recover"])
h.test_result("startup --recover records them as pending", statuses() == pending, "%s %s" % (statuses(), out))

out = call(["startup"])
h.test_result("a second startup keeps them pending", statuses() == pending, "%s %s" % (statuses(), out))
h.test_result("startup itself launches nothing", not launched, launched)

sent = []


def runner(argv, stdin_bytes, env, timeout, cwd):
    sent.append(list(argv))
    return 0, "", ""


orch = Orchestrator(REPO, TMP, Gateway(dry_run=False, runner=runner), cfg={"max_running": 5},
                    issue_states=lambda numbers: {})
orch.acquire()
try:
    orch.tick(datetime.now(timezone.utc))
finally:
    orch.release()

for issue in ISSUES:
    resumes = [a for a in sent if a[3:6] == ["resume", REPO, str(issue)]]
    h.test_result("a live Tower tick sends #%d one resume" % issue, len(resumes) == 1, sent)

h.summarize_and_exit()
