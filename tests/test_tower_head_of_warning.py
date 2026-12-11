#!/usr/bin/env python3
"""
Tower server _head_of: a recorded worktree whose head cannot be read logs one warning on the
'tower' logger; no recorded worktree, or a readable one, logs none.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-head-of-warning-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")
# Keep git from finding a repository other than the ones made here.
for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
    os.environ.pop(var, None)
os.environ["GIT_CEILING_DIRECTORIES"] = str(TMP)
for sub in ("userhome", "flow3", "tower", "plain", "repo"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import server as tower_server  # noqa: E402

REPO = "delta"
h = Harness("Tower server: _head_of failure warning")


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno == logging.WARNING:
            self.messages.append(record.getMessage())


def head_of(flow_name: str, worktree: Optional[str]) -> Tuple[Optional[str], List[str]]:
    row: Any = {"name": flow_name}
    if worktree is not None:
        row["worktree"] = worktree
    capture = Capture()
    logger = logging.getLogger("tower")
    logger.addHandler(capture)
    try:
        head = tower_server.TowerApp._head_of(REPO, flow_name, {REPO: [row]}, {})
    finally:
        logger.removeHandler(capture)
    return head, capture.messages


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(TMP / "repo"), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


git("init", "-q")
git("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
    "commit", "-q", "--allow-empty", "--no-verify", "-m", "first")
SHA = git("rev-parse", "HEAD")

head, warnings = head_of("7-broken-flow", str(TMP / "plain"))
h.test_result("a worktree that is not a git repo gives None", head is None, repr(head))
h.test_result("it logs exactly one warning", len(warnings) == 1, repr(warnings))
h.test_result("the warning names the repo, the flow and the problem",
              len(warnings) == 1 and all(part in warnings[0] for part in
                                         (REPO, "7-broken-flow", "cannot read the head of flow")),
              repr(warnings))

head_again, warnings_again = head_of("7-broken-flow", str(TMP / "plain"))
h.test_result("a second read of the same unreadable head gives None and no further warning",
              head_again is None and warnings_again == [], "%r %r" % (head_again, warnings_again))

head, warnings = head_of("8-no-worktree", None)
h.test_result("a flow with no recorded worktree gives None and no warning",
              head is None and warnings == [], "%r %r" % (head, warnings))

head, warnings = head_of("9-good-flow", str(TMP / "repo"))
h.test_result("a valid git worktree gives its HEAD sha and no warning",
              head == SHA and warnings == [], "%r %r" % (head, warnings))

h.summarize_and_exit()
