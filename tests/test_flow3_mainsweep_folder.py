#!/usr/bin/env python3
"""
The folder the main-check sweep runs the full check in (#1511): its name, the `Folder:` line of a red report,
and no reuse of a recorded pass while red. Runner tests on a temp bare origin with a fake check. No network.
"""
import _test_harness  # noqa: F401  (isolates direct runs)

import io
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-msfolder-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ.pop("FLOW3_CONFIG_HOME", None)
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import checks, gitops, mainsweep, scratch  # noqa: E402

h = Harness("flow3 mainsweep folder")
FOLDER = "0000-driver-merge-test"
FOLDER_LINE = "Folder: " + FOLDER

# The name itself.
name = getattr(scratch, "SWEEP_CHECKOUT", "")
h.test_result("SWEEP_CHECKOUT is lowercase/digits/hyphens, holds `driver`, at most 22 long",
              bool(re.fullmatch(r"[a-z0-9-]+", name)) and "driver" in name and len(name) <= 22, repr(name))

# Pure text rules on a red with and without `folder`.
OLD_RED = {"tip": "0123456789abcdef", "suspects": ["aaa one"], "output_path": "/logs/x.log", "merges": 1}
NEW_RED = dict(OLD_RED, folder=FOLDER)
rep = mainsweep.red_report("main", OLD_RED)
h.test_result("red_report without folder: no folder line, last line is Output",
              "folder" not in rep.lower() and rep.splitlines()[-1] == "Output: /logs/x.log", rep)
for label, text in [("inbox_line", lambda red: mainsweep.inbox_line({"repo": "r", "base": "main", "red": red})),
                    ("merge_hold", lambda red: mainsweep.merge_hold({"red": red}, 5))]:
    h.test_result("%s is the same with and without folder" % label,
                  text(OLD_RED) is not None and text(OLD_RED) == text(NEW_RED), repr(text(NEW_RED)))


# Runner.
def sh(args: List[str], cwd: Path) -> None:
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


# Records its folder's name; fails when that name holds `driver`, unless the `pass` file exists.
CHECK_PY = '''
import os, sys
d, here = sys.argv[1], os.path.basename(os.getcwd())
open(d + "/runs", "a").write(here + "\\n")
sys.exit(1 if "driver" in here and not os.path.exists(d + "/pass") else 0)
'''


class Repo:
    def __init__(self, repo: str, install: Optional[str] = None, seed: bool = True) -> None:
        self.ctl = TMP / (repo + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        origin = TMP / "owner" / (repo + ".git")
        origin.parent.mkdir(exist_ok=True)
        self.clone = TMP / repo
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        self.cfg = SimpleNamespace(base="main", install=install, check_timeout_secs=120, check_sweep_every=1,
                                   check_full="python3 %s/check.py %s" % (self.ctl, self.ctl))
        self.land("init")
        if seed:
            self.sweep()  # records the starting point

    def land(self, subject: str) -> None:
        (self.clone / (subject + ".txt")).write_text("m\n")
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", subject], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)

    def record_pass(self, repo: str) -> None:
        checks.record_pass(repo, gitops.tree_id(self.clone, "HEAD"), self.cfg.check_full)

    def runs(self) -> List[str]:
        p = self.ctl / "runs"
        return p.read_text().splitlines() if p.exists() else []

    def sweep(self, force: bool = False) -> Any:
        out, err = io.StringIO(), io.StringIO()
        code = mainsweep.run(self.clone, self.cfg, force=force, out=out, err=err)
        return code, out.getvalue(), err.getvalue()


r = Repo("folder")
r.land("one")
code, out, err = r.sweep()
h.test_result("due sweep, no recorded pass: the full check runs once, in %s" % FOLDER,
              r.runs() == [FOLDER], repr(r.runs()) + out + err)
h.test_result("a check that fails only under `driver`: exit 1 and stderr names the folder",
              code == 1 and FOLDER_LINE in err.splitlines(), out + err)
status = io.StringIO()
mainsweep.status(r.clone, r.cfg, out=status)
h.test_result("--status names the folder of the red", FOLDER_LINE in status.getvalue().splitlines(),
              status.getvalue())
tip_dir = TMP / "control" / "tip"
tip_dir.mkdir(parents=True)
h.test_result("control: the same check passes in a folder named tip",
              subprocess.run(r.cfg.check_full, shell=True, cwd=str(tip_dir)).returncode == 0)

(r.ctl / "runs").unlink()
r.record_pass("folder")
code, out, err = r.sweep()
h.test_result("red with a recorded pass for the tree: the check still runs once and its red stands",
              code == 1 and len(r.runs()) == 1 and "red" in mainsweep.read_state(r.clone), repr(r.runs()) + out + err)
(r.ctl / "pass").write_text("")
code, out, err = r.sweep()
h.test_result("red with a recorded pass: a passing run clears it",
              code == 0 and len(r.runs()) == 2 and "red" not in mainsweep.read_state(r.clone),
              repr(r.runs()) + out + err)
r.land("two")
r.record_pass("folder")
code, out, err = r.sweep()
h.test_result("not red with a recorded pass: green with no run",
              code == 0 and len(r.runs()) == 2 and "nothing run" in out, repr(r.runs()) + out + err)

# A red with no recorded green sweep: only a run may clear it, and no path may treat it as a starting point.
nog = Repo("nogreen", seed=False)
nog.land("one")
code, out, err = nog.sweep(force=True)
st = mainsweep.read_state(nog.clone)
h.test_result("forced first sweep with no green recorded: a failing check records red and no last_green",
              code == 1 and "red" in st and not st.get("last_green") and len(nog.runs()) == 1,
              repr(nog.runs()) + out + err)
code, out, err = nog.sweep()
h.test_result("plain sweep after that red runs the check again and stays red on failure",
              code == 1 and len(nog.runs()) == 2 and "red" in mainsweep.read_state(nog.clone),
              repr(nog.runs()) + out + err)
(nog.ctl / "pass").write_text("")
code, out, err = nog.sweep()
st = mainsweep.read_state(nog.clone)
h.test_result("plain sweep after that red clears it only on a passing run",
              code == 0 and len(nog.runs()) == 3 and "red" not in st and bool(st.get("last_green")),
              repr(nog.runs()) + out + err)

nos = Repo("nostart", seed=False)
nos.land("one")
(nos.ctl / "pass").unlink(missing_ok=True)
nos.sweep(force=True)
spawned: List[Any] = []
res = mainsweep.start_if_due_at(nos.clone, nos.cfg, spawner=lambda args, log: spawned.append(args) or 0)
st = mainsweep.read_state(nos.clone)
h.test_result("start_if_due on a red with no green recorded: starts a sweep, keeps the red, writes no last_green",
              res.outcome == mainsweep.STARTED and len(spawned) == 1 and "red" in st and not st.get("last_green"),
              repr(res))

inst = Repo("inst", install="python3 -c 'import sys; sys.exit(3)'")
inst.land("one")
before = mainsweep.read_state(inst.clone)
code, out, err = inst.sweep()
h.test_result("failed install: exit 2, state unchanged, message names the failure and the folder",
              code == 2 and mainsweep.read_state(inst.clone) == before and "install command failed" in err
              and FOLDER in err, out + err)

h.summarize_and_exit()
