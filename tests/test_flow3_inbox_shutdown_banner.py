#!/usr/bin/env python3
"""T8: `flow3 inbox` and `flow3 status` during a shutdown: banner, waiting line, and a skipped flow's reason."""
import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-inbox-banner-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from scripts.flow3 import cli, shutdown  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402

h = Harness("flow3 inbox shutdown banner")
REPO = "proj"
WAITING, SKIPPED = 6101, 6102
SKIP_REASON = "worktree was deleted"
BANNER = re.compile(r"^\S.*(shut(ting)?[ -]?down)", re.IGNORECASE)  # an unindented line, not a flow row
RELEASE = re.compile(r"flow3 release|release with", re.IGNORECASE)


def parked(issue):
    flow = FlowDir.create(REPO, issue, "Flow %d" % issue, TMP)
    stop = make_stop("held", "parked at a step boundary", "worktree", "flow3 resume %s %d" % (REPO, issue))
    flow.set_flow_state(FlowState(stage="worktree", status="stopped", stop=stop))
    return flow


def output(command):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        cli.main([command, "--repo", REPO])
    return out.getvalue()


def about(text, flow, issue):
    """The lines about one flow: its row or stop heading, and the lines indented under it."""
    found, inside = [], False
    for line in text.splitlines():
        if not line.startswith("    "):
            inside = line.startswith(("  %s/%s " % (REPO, flow.name), "  #%d " % issue))
        if inside:
            found.append(line)
    return "\n".join(found)


waiting, skipped = parked(WAITING), parked(SKIPPED)

# Draining, with one flow waiting to be restarted.
shutdown.begin([])
shutdown.add_pending(REPO, WAITING, waiting.name)
for command in ("status", "inbox"):
    text = output(command)
    h.test_result(command + ": shows the shutdown banner", any(BANNER.search(x) for x in text.splitlines()), text)
    h.test_result(command + ": the parked flow is waiting for Tower",
                  "waiting for tower" in about(text, waiting, WAITING).lower(), text)
    h.test_result(command + ": no release command and no #None",
                  not RELEASE.search(text) and "#None" not in text, text)

# Starting up: one flow still waits, another could not be restarted.
shutdown.add_pending(REPO, SKIPPED, skipped.name)
shutdown.mark(REPO, SKIPPED, "skipped", reason=SKIP_REASON)
shutdown.set_phase("starting")
for command in ("status", "inbox"):
    text = output(command)
    h.test_result(command + " while starting: the pending flow is still waiting for Tower",
                  "waiting for tower" in about(text, waiting, WAITING).lower(), text)
    block = about(text, skipped, SKIPPED)
    h.test_result(command + ": a skipped flow shows its reason", SKIP_REASON in block, text)
    h.test_result(command + ": a skipped flow is not waiting for Tower",
                  bool(block) and "waiting for tower" not in block.lower(), text)
    h.test_result(command + " while starting: no release command and no #None",
                  not RELEASE.search(text) and "#None" not in text, text)

h.summarize_and_exit()
