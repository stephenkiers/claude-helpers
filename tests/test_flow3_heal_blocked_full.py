#!/usr/bin/env python3
"""
Tests for scripts/flow3/heal.py: a fixer blocked on the environment during the full check leads to the install and
then the full command again, not the fast one (#1509). No model is called: the fixer is a stub that reports blocked.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, heal  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import CheckRun  # noqa: E402

h = Harness("flow3 heal blocked full check")

# One log holds every check and install in order. The check is red until the install has run.
ctl = TMP / "ctl"
ctl.mkdir()
(ctl / "check.sh").write_text(
    'echo "$1" >> "%s/log"\n'
    '[ -f "%s/installed" ] && exit 0\n'
    'echo "FAILED tests/test_a.py::test_one - assert 1 == 2"\n'
    'exit 1\n' % (ctl, ctl))
(ctl / "install.sh").write_text('echo install >> "%s/log"\ntouch "%s/installed"\n' % (ctl, ctl))

clone = TMP / "blocked-full"
fresh_repo(TMP, TMP / "blocked-full-origin.git", clone, {
    ".claude/flow.yaml": "\n".join([
        "provider: local",
        "check:",
        "  fast: 'sh %s/check.sh fast'" % ctl,
        "  full: 'sh %s/check.sh full'" % ctl,
        "  confirm_red: false",
        "install: 'sh %s/install.sh'" % ctl]) + "\n",
    "README.md": "hi\n",
}, set_head=True)
flow = FlowDir.create("blocked-full", 1, "Heal blocked full", clone)
flow.set("worktree", str(clone))
flow.set("base", "main")
ctx = context.build(flow)


def blocked_fixer(_run: CheckRun, _rnd: int) -> None:
    raise heal.blocked_stop(ctx, "fixer", {
        "status": "blocked", "summary": "could not",
        "blocked": {"reason": "A plugin is not installed.", "needs": "environment", "what": "the plugin"}}, None, [])


run: Optional[CheckRun] = None
error = ""
try:
    run = heal.check(ctx, "full", fixer=blocked_fixer)
except Exception as exc:  # reported as a test failure below
    error = repr(exc)
log = (ctl / "log").read_text().split() if (ctl / "log").exists() else []

h.test_result("T21: a blocked fixer in the full check runs the install and then the full command, not the fast one",
              log == ["full", "install", "full"], "log=%r %s" % (log, error))
h.test_result("T21: the green result returned is the full command's",
              run is not None and run.ok and run.command == ctx.cfg.check_full,
              error or repr(run))


if __name__ == "__main__":
    h.summarize_and_exit()
