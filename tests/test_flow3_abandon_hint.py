#!/usr/bin/env python3
"""`flow3 abandon`: the cleanup hint names only what is still there to remove."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-abandon-hint-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402

h = Harness("flow3 abandon hint")


def sh(args, cwd):
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


PROJECT = TMP / "project"
PROJECT.mkdir()
sh(["git", "init", "-q", "-b", "main"], PROJECT)
sh(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty",
    "-m", "init"], PROJECT)
sh(["git", "branch", "flow3/1-present"], PROJECT)


def abandon(repo, branch, worktree, repo_root=PROJECT):
    """Abandon a fresh stopped flow that records this branch and worktree. Returns (rc, output)."""
    flow = FlowDir.create(repo, 1, "Ticket 1", repo_root)
    stop = make_stop("human", "taken over by hand", "plan", "resume")
    flow.set_flow_state(FlowState(stage="plan", status="stopped", stop=stop))
    flow.set("branch", branch)
    flow.set("worktree", str(worktree))
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(["abandon", "1", "--repo", repo], stages={})
    return rc, out.getvalue() + err.getvalue()


WORKTREE = TMP / "worktree"
WORKTREE.mkdir()
GONE = TMP / "no-such-worktree"

# ---- T12: the branch is absent -------------------------------------------------------------------
rc, text = abandon("absent", "flow3/1-absent", WORKTREE)
h.test_result("T12 an absent branch gets no 'git branch -D' line",
              rc == 0 and "git branch -D" not in text, text)
h.test_result("T12 the worktree that exists is still listed",
              "Left in place" in text and "  git worktree remove %s" % WORKTREE in text, text)

# ---- T12: the branch exists ----------------------------------------------------------------------
rc, text = abandon("present", "flow3/1-present", GONE)
h.test_result("T12 an existing branch gets its 'git branch -D' line",
              rc == 0 and "Left in place" in text and "  git branch -D flow3/1-present" in text
              and "git worktree remove" not in text, text)

# ---- T12: neither exists -------------------------------------------------------------------------
rc, text = abandon("neither", "flow3/1-absent", GONE)
h.test_result("T12 with no worktree and no branch there is no 'Left in place' paragraph",
              rc == 0 and "Abandoned" in text and "Left in place: the worktree and branch" not in text
              and "git branch -D" not in text and "git worktree remove" not in text, text)

# ---- T12: git cannot answer ----------------------------------------------------------------------
rc, text = abandon("noroot", "flow3/1-unknown", GONE, repo_root=TMP / "no-such-root")
h.test_result("T12 when repo_root is gone the branch line is kept",
              rc == 0 and "Left in place" in text and "  git branch -D flow3/1-unknown" in text, text)

h.summarize_and_exit()
