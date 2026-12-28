#!/usr/bin/env python3
"""Tests for the ship stage and human steps: a pasted result never reaches the PR text. Local provider and
the fake `claude`; no network."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-ship-steps-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, human_steps as hs, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 ship: human steps")
heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]
NOW = "2026-12-26T10:00:00+00:00"
VALUE = "billing-project-7731-blue"
BODY = "Wire up payments.\n\n## Human steps\n- [ ] Create the cloud project\n  Bring back: the project ID\n"
LEAKY = {"title": "Add feature X", "body": "This uses %s for billing." % VALUE}
CLEAN = {"title": "Add feature X", "body": "This adds billing."}


def sandbox(name, script):
    """A flow ready to ship whose one human step is done with VALUE; `script` drives the fake claude."""
    origin, clone, wt = TMP / (name + "-origin.git"), TMP / name, TMP / (name + "-wt")
    check = "  fast: 'true'\n  full: 'true'\n"
    fresh_repo(TMP, origin, clone, {".claude/flow.yaml": "provider: local\ncheck:\n" + check}, set_head=True)
    flow = FlowDir.create(name, 1, "Add feature X", clone)
    branch = "flow3/1-add-feature-x"
    gitops.create_worktree(clone, wt, branch, "origin/main")
    for key, value in (("worktree", str(wt)), ("branch", branch), ("base", "main")):
        flow.set(key, value)
    flow.set_data("plan", {"phase": "done", "plan": {"goal": "Add billing.", "units": []}})
    (wt / "x.txt").write_text("x\n")
    ctx = context.build(flow)
    ctx.provider.create_issue("Add feature X", BODY)
    book = hs.sync(flow, ctx.provider.get_issue(1))
    hs.complete(flow, book.steps[0].id, VALUE, now=NOW)
    path, log = TMP / (name + "-script.json"), TMP / (name + "-log.jsonl")
    path.write_text(json.dumps(script))
    os.environ["FLOW3_FAKE_SCRIPT"], os.environ["FLOW3_FAKE_LOG"] = str(path), str(log)
    return ctx, origin / "flow3" / "prs" / "1.json", log


def pr_text_calls(log):
    lines = log.read_text().splitlines() if log.exists() else []
    return sum(1 for line in lines if json.loads(line)["role"] == "pr_text")


# -- T25: a clean second text is what opens the PR
ctx, pr_file, log = sandbox("once", {"calls": [{"role": "pr_text", "output": LEAKY}],
                                     "default": {"output": CLEAN}})
try:
    res = ship.run(ctx)
    pr = json.loads(pr_file.read_text()) if pr_file.exists() else {}
    h.test_result("T25 PR text holding a stored result is regenerated once",
                  res.kind == "done" and pr_text_calls(log) == 2, "%s calls=%d" % (res, pr_text_calls(log)))
    h.test_result("T25 the opened PR carries the regenerated text, without the value",
                  "This adds billing." in pr.get("body", "") and VALUE not in json.dumps(pr), str(pr))
except FlowStop as exc:
    h.test_result("T25 PR text holding a stored result is regenerated once", False, str(exc))

# -- T25: a second leak stops the flow
ctx, pr_file, log = sandbox("twice", {"calls": [], "default": {"output": LEAKY}})
stop = None
try:
    ship.run(ctx)
except FlowStop as exc:
    stop = exc
h.test_result("T25 a second leaking text stops the flow after one regeneration",
              stop is not None and pr_text_calls(log) == 2, "%s calls=%d" % (stop, pr_text_calls(log)))
h.test_result("T25 no PR is opened", not pr_file.exists())
said = "" if stop is None else " ".join([str(stop), stop.reason, str(stop.evidence)] + stop.tried)
h.test_result("T25 the stop does not contain the value", stop is not None and VALUE not in said)

h.summarize_and_exit()
