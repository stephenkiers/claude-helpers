#!/usr/bin/env python3
"""T7: `flow3 hold --epic N` (dry run, idempotence), and what a hold refuses: resume and --merge."""
import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-hold-")).resolve()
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

h = Harness("flow3 cli hold")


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


proj = make_repo("proj")
REPO = repoconfig.repo_name(proj)
repoconfig.doctor_passed = lambda root: True  # cmd_run refuses to start until doctor passes
PLAN.write_text(json.dumps({"2": {"plan": {"mode": "stop"}}}))
call(["run", "1", "--repo-root", str(proj)])  # reaches the merge gate
call(["run", "2", "--repo-root", str(proj)])  # stops at plan
tickets.add(REPO, EPIC, "Epic", requires=[1, 2], kind="epic")
PLAN.write_text("{}")

hold_file = hold.holds_dir(REPO) / ("epic-%d.json" % EPIC)


def hold_files():
    d = hold.holds_dir(REPO)
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


rc, out, err = call(["hold", "--epic", str(EPIC), "--repo", REPO, "--dry-run"])
h.test_result("hold --epic --dry-run lists the covered issues and writes no hold file",
              rc == 0 and "#1" in out + err and "#2" in out + err and not hold_file.exists()
              and hold_files() == [], out + err)

rc, out, err = call(["hold", "--epic", str(EPIC), "--repo", REPO, "--reason", "freeze"])
first = hold_file.read_text() if hold_file.exists() else ""
h.test_result("hold --epic writes the epic hold file", rc == 0 and hold_files() == ["epic-100.json"], out + err)
rc, out, err = call(["hold", "--epic", str(EPIC), "--repo", REPO, "--reason", "freeze"])
h.test_result("hold --epic twice is idempotent: exit 0, one file, same hold",
              rc == 0 and hold_files() == ["epic-100.json"] and hold_file.read_text() == first
              and len(hold.active(REPO)) == 1, out + err)

rc, out, err = call(["resume", REPO, "2"])
h.test_result("resume of a held issue exits non-zero and names 'held' and 'flow3 release'",
              rc != 0 and "held" in err and "flow3 release" in err, out + err)

launched = []
real_launch = detach.launch_detached
detach.launch_detached = lambda args, log: launched.append(list(args)) or 4242
try:
    rc, out, err = call(["merge", "1", "--repo", REPO, "--merge"])
finally:
    detach.launch_detached = real_launch
fl = FlowDir.find(REPO, 1)
h.test_result("merge --merge on a held flow at the gate is refused and records nothing",
              rc != 0 and not launched and fl.flow_state().status == "merge_gate"
              and not any(e.get("kind") == "transition" and e.get("event") == "merge_decision"
                          for e in fl.events()), out + err)
