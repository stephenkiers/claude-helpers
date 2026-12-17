#!/usr/bin/env python3
"""T9: `flow3 say --epic N TEXT` fans one direction out to each not-done covered flow."""
import contextlib
import io
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-epicsay-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
PLAN = TMP / "fake-plan.json"
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)

from scripts.flow3 import cli, repoconfig, tickets, voice  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

STAGES = flow3_fake_stages.REGISTRY
EPIC = 100
TEXT = "use the new client everywhere"

h = Harness("flow3 cli epic say")


def make_repo(name):
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    seeded_repo(TMP, origin, clone, {"README.md": "hi\n"}, set_head=True)
    cfg = clone / ".claude" / "flow.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('provider: "local"\ncheck:\n  full: "true"\n')
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    for n in range(1, 4):
        (issues / ("%d.md" % n)).write_text("# Ticket %d\n\nBody of %d.\n" % (n, n))
    return clone


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv, stages=STAGES)
    return rc, out.getvalue(), err.getvalue()


def texts(issue):
    fl = FlowDir.find(REPO, issue)
    return [d.get("text") for d in (fl.get("directions") or []) if d.get("text") == TEXT]


proj = make_repo("proj")
REPO = repoconfig.repo_name(proj)
repoconfig.doctor_passed = lambda root: True  # cmd_run refuses to start until doctor passes
PLAN.write_text(json.dumps({"2": {"plan": {"mode": "stop"}}, "3": {"plan": {"mode": "stop"}}}))
call(["run", "1", "--repo-root", str(proj)])  # reaches the merge gate
call(["merge", "1", "--repo", REPO, "--merge", "--wait"])  # flow 1 is done
call(["run", "2", "--repo-root", str(proj)])  # stops at plan
call(["run", "3", "--repo-root", str(proj)])  # stops at plan
tickets.add(REPO, EPIC, "Epic", requires=[1, 2, 3], kind="epic")
PLAN.write_text("{}")

h.test_result("setup: flow 1 is done", FlowDir.find(REPO, 1).flow_state().status == "done")

# One write fails: flow 3.
bad_path = FlowDir.find(REPO, 3).path
real_say = voice.say


def flaky_say(flow, *a, **kw):
    if Path(flow.path) == Path(bad_path):
        raise OSError("disk full")
    return real_say(flow, *a, **kw)


voice.say = flaky_say
try:
    rc, out, err = call(["say", "--epic", str(EPIC), "--repo", REPO, TEXT])
finally:
    voice.say = real_say
h.test_result("one failing flow: exit non-zero, others delivered once, done flow skipped, failure reported",
              rc != 0 and texts(2) == [TEXT] and texts(1) == [] and texts(3) == []
              and "#3" in out + err and "#1" in out + err, out + err)

rc, out, err = call(["say", "--epic", str(EPIC), "--repo", REPO, TEXT])
h.test_result("saying again adds no duplicates and delivers to the flow that failed",
              rc == 0 and texts(2) == [TEXT] and texts(3) == [TEXT] and texts(1) == [], out + err)
