#!/usr/bin/env python3
"""Regression tests for the merge stage and human steps: a blocked merge leaves the flow parked on no steps gate,
and the merge's record holds each step without its result. One local-provider sandbox, no network."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-mergegate-steps-review-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, human_steps as hs, mergegate, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402

h = Harness("flow3 mergegate: human steps review fixes")
heal._sleep = runner._sleep = mergegate._sleep = lambda s: None  # type: ignore[assignment]
NOW = "2026-12-26T10:00:00+00:00"
RESULT = "proj-alpha-123456"
BODY = "Wire up payments.\n\n## Human steps\n- [ ] Turn on billing (before merge)\n  Bring back: the ID\n"


def scenario():
    origin, clone, wt = TMP / "origin.git", TMP / "steps", TMP / "steps-wt"
    check = "  fast: 'true'\n  full: 'true'\n"
    fresh_repo(TMP, origin, clone, {".claude/flow.yaml": "provider: local\ncheck:\n" + check}, set_head=True)
    flow = FlowDir.create("steps", 1, "Add feature X", clone)
    branch = "flow3/1-add-feature-x"
    gitops.create_worktree(clone, wt, branch, "origin/main")
    for key, value in (("worktree", str(wt)), ("branch", branch), ("base", "main")):
        flow.set(key, value)
    (wt / "x.txt").write_text("x\n")
    gitops.commit_all(wt, "Issue #1: Add feature X")
    gitops.push(wt, branch)
    ctx = context.build(flow)
    ctx.provider.create_issue("Add feature X", BODY)
    pr = ctx.provider.open_pr(branch, "main", "Add feature X", "body\n\nCloses #1")
    flow.set("pr", pr.number)
    flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X", "head": gitops.head_sha(wt)})
    flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))

    res = mergegate.run(ctx)
    h.test_result("a blocked merge goes back to the gate and waits on no steps gate",
                  res.info.get("human_steps") is True and hs.load(flow).parked is None,
                  "%s %s" % (res, hs.load(flow)))

    hs.complete(flow, hs.load(flow).steps[0].id, RESULT, now=NOW, head=gitops.head_sha(wt))
    res = mergegate.run(ctx)
    written = "\n".join(p.read_text(errors="replace") for p in flow.path.rglob("*.md"))
    h.test_result("the merge record holds the step, its status and who, never the result",
                  "Turn on billing" in written and "via person" in written and RESULT not in written,
                  "%s %s" % (res, written[-600:]))


try:
    scenario()
except Exception as exc:  # report a crash as a failure
    h.test_result("scenario raised", False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
