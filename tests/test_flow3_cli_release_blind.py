#!/usr/bin/env python3
"""T8: `flow3 release --epic N` lifts only the epic hold and resumes only the flows it should."""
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

TMP = Path(temp_dir(prefix="flow3-release-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
PLAN = TMP / "fake-plan.json"
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)

from scripts.flow3 import cli, detach, hold, repoconfig, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

STAGES = flow3_fake_stages.REGISTRY
EPIC = 100

h = Harness("flow3 cli release")


def make_repo(name):
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    seeded_repo(TMP, origin, clone, {"README.md": "hi\n"}, set_head=True)
    cfg = clone / ".claude" / "flow.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('provider: "local"\ncheck:\n  full: "true"\n')
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    for n in range(1, 5):
        (issues / ("%d.md" % n)).write_text("# Ticket %d\n\nBody of %d.\n" % (n, n))
    return clone


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv, stages=STAGES)
    return rc, out.getvalue(), err.getvalue()


proj = make_repo("proj")
REPO = repoconfig.repo_name(proj)
repoconfig.doctor_passed = lambda root: True  # cmd_run refuses to start until doctor passes
# #1, #2 and #4 stop as 'held'; #3 stops on a usage limit.
PLAN.write_text(json.dumps({
    "1": {"plan": {"mode": "stop", "cls": "held"}},
    "2": {"plan": {"mode": "stop", "cls": "held"}},
    "3": {"plan": {"mode": "stop", "cls": "limit"}},
    "4": {"plan": {"mode": "stop", "cls": "held"}},
}))
for n in (1, 2, 3, 4):
    call(["run", str(n), "--repo-root", str(proj)])
tickets.add(REPO, EPIC, "Epic", requires=[1, 2, 3, 4], kind="epic")
PLAN.write_text("{}")
hold.place(REPO, "epic", EPIC, reason="freeze")
hold.place(REPO, "ticket", 4, reason="own hold")


def stopped(issue):
    return (FlowDir.find(REPO, issue).path / "stop.json").exists()


launched = []
real_launch = detach.launch_detached
detach.launch_detached = lambda args, log: launched.append(list(args)) or 4242
try:
    rc, out, err = call(["release", "--epic", str(EPIC), "--repo", REPO])
finally:
    detach.launch_detached = real_launch
text = out + err


def resumed(issue):
    return any(str(issue) in a for a in launched) or not stopped(issue)


remaining = [(x.scope, x.target) for x in hold.active(REPO)]
h.test_result("release --epic exits 0 and lifts only the epic hold", rc == 0 and remaining == [("ticket", 4)], text)
h.test_result("release --epic resumes held flows nothing else holds", resumed(1) and resumed(2), text)
h.test_result("release --epic leaves a limit-stopped flow stopped", not resumed(3), text)
h.test_result("release --epic leaves a flow with its own ticket hold stopped and reports it held",
              not resumed(4) and "#4" in text and "held" in text, text)

rc, out, err = call(["release", "--epic", str(EPIC), "--repo", REPO])
h.test_result("releasing a scope that is not held exits 0 with 'nothing is held'",
              rc == 0 and "nothing is held" in (out + err).lower(), out + err)
