#!/usr/bin/env python3
"""T11: `resume --auto` on a flow parked holding a one-attempt release runs with that release, foreground and
detached, and records no human answer."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-shutdown-release-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from scripts.flow3 import cli, detach  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import HUMAN_ANSWER, FlowState, StageResult, make_stop  # noqa: E402

h = Harness("flow3 cli shutdown held release")
REPO = "proj"
SPEC = "tests/test_spec.py"

seen: List[Any] = []  # the release in force each time the implement stage ran


def implement(ctx: Any) -> StageResult:
    seen.append((ctx.flow.data("fix_progress") or {}).get("resume_released"))
    return StageResult("done")


STAGES = {"implement": implement, "review": lambda ctx: StageResult("needs_human")}


def build_ctx(flow: FlowDir) -> Any:
    return SimpleNamespace(flow=flow, cfg=SimpleNamespace(protected_paths=[], hard_usd=None))


def parked(issue: int) -> FlowDir:
    """A flow held before its implement stage while it had a release for SPEC that had not run."""
    flow = FlowDir.create(REPO, issue, "Flow %d" % issue, TMP)
    flow.set("repo_root", "")  # no checkout, so no repo config is read
    flow.set("protected", [SPEC])  # the flow's spec test files: only these can be released
    stop = make_stop("held", "shutting down", "implement", "flow3 resume %d" % issue,
                     blocked={"needs": "other_file", "files": [SPEC], "what": "", "role": "implementer"})
    flow.set_flow_state(FlowState(stage="implement", status="stopped", stop=stop))
    flow.set_data("held_release", {"paths": [SPEC]})
    return flow


def call(argv: List[str]) -> Any:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv, stages=STAGES, build_ctx=build_ctx)
    return rc, out.getvalue() + err.getvalue()


def human_answers(flow: FlowDir) -> List[Any]:
    return [e for e in flow.events() if e.get("kind") == HUMAN_ANSWER]


# Foreground: the stage runs in this process.
flow = parked(31)
rc, out = call(["resume", REPO, "31", "--auto"])
h.test_result("resume --auto runs the stage with the held release", rc == 0 and seen == [[SPEC]],
              "rc=%s seen=%r %s" % (rc, seen, out))
h.test_result("resume --auto records no human answer", human_answers(flow) == [], str(human_answers(flow)))

# Detached: capture what the background driver is started with, then run exactly that.
del seen[:]
launched: List[List[str]] = []
detach.launch_detached = lambda args, log: launched.append(list(args)) or 4242
flow = parked(32)
rc, out = call(["resume", REPO, "32", "--auto", "--detach"])
h.test_result("resume --auto --detach starts one driver", rc == 0 and len(launched) == 1,
              "rc=%s launched=%r %s" % (rc, launched, out))
if launched:
    rc, out = call(launched[0])
h.test_result("the detached driver runs the stage with the held release", rc == 0 and seen == [[SPEC]],
              "rc=%s seen=%r launched=%r %s" % (rc, seen, launched, out))
h.test_result("the detached resume records no human answer", human_answers(flow) == [], str(human_answers(flow)))

h.summarize_and_exit()
