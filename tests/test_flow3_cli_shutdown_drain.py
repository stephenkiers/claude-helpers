#!/usr/bin/env python3
"""T3: `flow3 shutdown` reports what is still live and kills nothing; while draining, `run` is refused."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-shutdown-cli-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from scripts.flow3 import agents, cli, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.watch import LAUNCH_FILE  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

h = Harness("flow3 cli shutdown drain")

clone = TMP / "proj"
seeded_repo(TMP, TMP / "origin.git", clone, {"README.md": "hi\n"}, set_head=True)
(clone / ".claude").mkdir()
(clone / ".claude" / "flow.yaml").write_text('provider: "local"\ncheck:\n  full: "true"\n')
(TMP / "origin.git" / "flow3" / "issues").mkdir(parents=True)
(TMP / "origin.git" / "flow3" / "issues" / "9.md").write_text("# Ticket 9\n\nBody.\n")
REPO = repoconfig.repo_name(clone)
repoconfig.doctor_passed = lambda root: True  # cmd_run refuses to start until doctor passes

NOT_SAFE = re.compile(r"\bnot\b[^\n]{0,30}\bsafe\b|\bunsafe\b", re.IGNORECASE)


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(argv, stages=flow3_fake_stages.REGISTRY)
        except SystemExit as exc:  # argparse rejects an unknown command this way
            rc = exc.code
    return rc, out.getvalue() + err.getvalue()


def make_flow(issue, status):
    flow = FlowDir.create(REPO, issue, "Flow %d" % issue, clone)
    set_status(flow, status)
    return flow


def set_status(flow, status):
    flow.update(lambda doc: doc["flow"].update(status=status))


def sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)


driver, launched, agent = sleeper(), sleeper(), sleeper()
try:
    # A driver holding its run lock.
    locked = make_flow(4101, "running")
    (locked.path / ".driver.json").write_text(json.dumps({"pid": driver.pid, "ts": time.time()}))
    with nonblocking_flock(locked.path / ".run.lock"):
        rc, out = call(["shutdown"])
    h.test_result("a held run lock: the running flow is reported with its pid",
                  "4101" in out and str(driver.pid) in out, out)
    h.test_result("a held run lock: not safe", bool(NOT_SAFE.search(out)), out)
    set_status(locked, "done")
    (locked.path / ".driver.json").unlink()

    # A detached driver that was launched and has not taken the lock yet.
    starting = make_flow(4202, "running")
    (starting.path / LAUNCH_FILE).write_text(json.dumps({"pid": launched.pid, "ts": time.time()}))
    rc, out = call(["shutdown"])
    h.test_result("a pending launch: reported with its pid", "4202" in out and str(launched.pid) in out, out)
    h.test_result("a pending launch: not safe", bool(NOT_SAFE.search(out)), out)
    set_status(starting, "done")
    (starting.path / LAUNCH_FILE).unlink()

    # An agent that is still running, with no driver.
    orphaned = make_flow(4303, "stopped")
    agents.record(orphaned.path / "agents", agent.pid, "implementer", "implement")
    rc, out = call(["shutdown"])
    h.test_result("a live agent: not safe", bool(NOT_SAFE.search(out)), out)

    h.test_result("shutdown kills nothing", all(p.poll() is None for p in (driver, launched, agent))
                  and agents.has_record(orphaned.path / "agents", agent.pid))
finally:
    for proc in (driver, launched, agent):
        proc.kill()
        proc.wait()

# A killed flow: still marked running, but no lock, launch or agent is left.
agents.forget(orphaned.path / "agents", agent.pid)
make_flow(4404, "running")
rc, out = call(["shutdown"])
h.test_result("a killed flow is reported as cut off", "4404" in out and "cut off" in out.lower(), out)
h.test_result("with nothing live it is safe",
              "safe" in out.lower() and not NOT_SAFE.search(out), out)

rc, out = call(["run", "9", "--repo-root", str(clone)])
h.test_result("run is refused during a shutdown, naming it",
              rc != 0 and ("shutdown" in out.lower() or "shutting down" in out.lower() or "startup" in out.lower()), out)
h.test_result("a refused run creates no flow", FlowDir.find(REPO, 9) is None, out)

h.summarize_and_exit()
