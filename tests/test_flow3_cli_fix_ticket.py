#!/usr/bin/env python3
"""
T26 (#1509): while main is red, the marked fix ticket merges without `--while-red` and every other ticket is refused
with a text that names the fix ticket. Driven through `cli.main` with fake stages; no model calls, no network.
"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-fixticket-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ.pop("FLOW3_CONFIG_HOME", None)
os.environ["HOME"] = str(TMP / "userhome")
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
(TMP / "userhome").mkdir()
PLAN = TMP / "fake-plan.json"
PLAN.write_text(json.dumps({}))
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)

from scripts.flow3 import cli, codepin, detach, mainsweep, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

h = Harness("flow3 cli fix ticket")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv, stages=flow3_fake_stages.REGISTRY)
    return rc, out.getvalue(), err.getvalue()


def names(text, issue):
    return re.search(r"(?<![0-9a-f])%d(?![0-9a-f])" % issue, text) is not None


# -- one repo with ticket 1 at the merge gate --------------------------------------------------
origin, proj = TMP / "proj-origin.git", TMP / "proj"
seeded_repo(TMP, origin, proj, {"README.md": "hi\n"}, set_head=True)
(proj / ".claude").mkdir()
(proj / ".claude" / "flow.yaml").write_text('provider: "local"\ncheck:\n  full: "true"\n')
(origin / "flow3" / "issues").mkdir(parents=True)
(origin / "flow3" / "issues" / "1.md").write_text("# Ticket 1\n\nBody.\n")
REPO = repoconfig.repo_name(proj)

call(["doctor", "--repo-root", str(proj)])
real_head = codepin.checkout_head
codepin.checkout_head = lambda: "c0ffee0000"
try:
    rc, out, err = call(["run", "1", "--repo-root", str(proj)])
finally:
    codepin.checkout_head = real_head
flow = FlowDir.find(REPO, 1)
h.test_result("setup: ticket 1 reaches the merge gate",
              flow is not None and flow.flow_state().status == "merge_gate", out + err)

launched = []
detach.launch_detached = lambda args, log: launched.append(list(args)) or 4243


def merge():
    """`merge 1 --merge` without --while-red: (went through, stderr)."""
    launched.clear()
    rc, _out, err = call(["merge", "1", "--repo", REPO, "--merge"])
    return rc == 0 and bool(launched), err


h.test_result("the mark is refused while main is not recorded red",
              mainsweep.set_fix_ticket(proj, 1) is False)

tip = sh(["git", "rev-parse", "HEAD"], proj)
state_file = mainsweep.state_path(proj)
assert state_file is not None
mainsweep.write_state(state_file, {"last_green": tip, "red": {"tip": tip, "suspects": ["x 1"], "merges": 1}})

# -- set, change, clear ------------------------------------------------------------------------
saved = mainsweep.set_fix_ticket(proj, 4711)
merged, err = merge()
h.test_result("another ticket is refused with a text that names the fix ticket",
              saved is True and not merged and names(err, 4711), err)

saved = mainsweep.set_fix_ticket(proj, 4712)
merged, err = merge()
h.test_result("changing the mark names the new fix ticket only",
              saved is True and not merged and names(err, 4712) and not names(err, 4711), err)

saved = mainsweep.set_fix_ticket(proj, 1)
merged, err = merge()
h.test_result("the marked fix ticket merges without --while-red", saved is True and merged, err)

saved = mainsweep.set_fix_ticket(proj, 0)
merged, err = merge()
h.test_result("clearing the mark holds the ticket again and names no fix ticket",
              saved is True and not merged and not names(err, 4712), err)

# -- the mark stays after a later red sweep ----------------------------------------------------
mainsweep.set_fix_ticket(proj, 1)
sh(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "more"],
   proj)
sh(["git", "push", "-q", "origin", "HEAD:main"], proj)
later = sh(["git", "rev-parse", "HEAD"], proj)
cfg = SimpleNamespace(base="main", install=None, check_timeout_secs=120, check_sweep_every=5, check_full="false")
code = mainsweep.run(proj, cfg, force=True, out=io.StringIO(), err=io.StringIO())
red = mainsweep.read_state(proj).get("red") or {}
h.test_result("setup: a later sweep records a newer red", code == 1 and red.get("tip") == later, repr((code, red)))
merged, err = merge()
h.test_result("the fix ticket still merges after a later red sweep", merged, err)

h.summarize_and_exit()
