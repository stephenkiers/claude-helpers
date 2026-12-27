#!/usr/bin/env python3
"""Tests for the merge and human steps: no merge decision or merge stage goes ahead while the person still has
something to do, or when the ticket cannot be read. One local-provider sandbox, no network."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import os
import sys
from pathlib import Path
from typing import Any, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-mergegate-steps-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import cli, context, gitops, heal, human_steps as hs, mergegate, runner  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, FlowStop, StageResult  # noqa: E402

h = Harness("flow3 mergegate: human steps")
heal._sleep = runner._sleep = mergegate._sleep = lambda s: None  # type: ignore[assignment]
NOW = "2026-12-26T10:00:00+00:00"
FIRST, ADDED = "Turn on billing", "Sign the data agreement"
BODY = "Wire up payments.\n\n## Human steps\n- [ ] %s (before merge)\n" % FIRST


def sandbox():
    """A shipped flow for issue 1 waiting at the merge gate, whose ticket holds one before-merge step."""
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
    hs.sync(flow, ctx.provider.get_issue(1))
    return origin, wt, flow, ctx, pr.number


origin, wt, flow, ctx, pr = sandbox()


def not_merged() -> bool:
    files = gitops.git(["ls-tree", "-r", "--name-only", "main"], origin).split()
    return "x.txt" not in files and ctx.provider.pr_state(pr) != "merged" and wt.is_dir()


# -- 1. the decision
merged: List[Any] = []


def merge_spy(c: Any) -> StageResult:
    merged.append(c)
    return StageResult("done")


out = io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
    rc = cli.main(["merge", "1", "--repo", "steps", "--merge"], stages={"merge": merge_spy}, build_ctx=context.build)
said = out.getvalue()
step = hs.load(flow).steps[0]
h.test_result("T20 a merge decision with an open before-merge step is refused and names the step",
              rc != 0 and (FIRST in said or step.id in said), "rc=%s %s" % (rc, said))
h.test_result("T20 the refused decision runs no merge and stays at the gate",
              not merged and flow.flow_state().status == "merge_gate", str(flow.flow_state()))

# -- 2. the merge stage, with every known step done but the ticket unreadable
hs.complete(flow, step.id, None, now=NOW, head=gitops.head_sha(wt))
issue_file = origin / "flow3" / "issues" / "1.md"
issue_file.rename(TMP / "1.md.away")
try:
    mergegate.run(ctx)
except (FlowStop, ProviderError):
    pass  # refusing loudly is as good as going back to the gate
h.test_result("T20 an unreadable issue does not merge", not_merged())

# -- 3. a step added to the ticket after the decision, seen from inside the merge line
(TMP / "1.md.away").rename(issue_file)
try:
    ctx.provider.edit_issue_body(1, BODY + "- [ ] %s (before merge)\n" % ADDED)
    res = mergegate.run(ctx)
    texts = [s.text for s in hs.load(flow).steps if s.status == "open"]
    h.test_result("T20 a step added while in the merge line goes back to the merge gate",
                  res.kind == "done" and res.info.get("human_steps") is True and texts == [ADDED],
                  "%s %s" % (res, texts))
    h.test_result("T20 the added step stops the merge", not_merged())
except Exception as exc:  # report a crash as a failure
    h.test_result("T20 a step added while in the merge line goes back to the merge gate", False,
                  "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
