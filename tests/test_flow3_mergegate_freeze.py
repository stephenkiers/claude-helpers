#!/usr/bin/env python3
"""
T27 (#1509): a flow approved before main turned red does not merge while it is in the merge line, and merges on
resume once main is green; an approval given with `--while-red` still merges. Driven through `cli.main` with the real
merge stage (fakes for the earlier stages) on the local provider. No model calls, no network.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-freeze-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ.pop("FLOW3_CONFIG_HOME", None)
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)
os.environ["HOME"] = str(TMP / "userhome")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
(TMP / "userhome").mkdir()
PLAN = TMP / "fake-plan.json"
PLAN.write_text(json.dumps({}))
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)

from scripts.flow3 import cli, codepin, context, gitops, mainsweep, mergegate, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

h = Harness("flow3 mergegate freeze")
codepin.checkout_head = lambda: "c0ffee0000"
mainsweep._spawn = lambda args, log: 4243  # a due sweep after a merge is not started for real

BEFORE_MERGE = []  # run once as the merge stage starts, after the approval


def merge_stage(ctx):
    while BEFORE_MERGE:
        BEFORE_MERGE.pop()()
    return mergegate.run(ctx)


STAGES = dict(flow3_fake_stages.REGISTRY, merge=merge_stage)


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv, stages=STAGES)
    return rc, out.getvalue() + err.getvalue()


class Box:
    """Ticket 1 of its own repo at the merge gate, with a pushed branch and an open PR."""

    def __init__(self, name):
        self.origin, self.proj = TMP / (name + "-origin.git"), TMP / name
        yml = 'provider: "local"\ncheck:\n  fast: "true"\n  full: "true"\n'
        seeded_repo(TMP, self.origin, self.proj, {"README.md": "hi\n", ".claude/flow.yaml": yml}, set_head=True)
        (self.origin / "flow3" / "issues").mkdir(parents=True)
        (self.origin / "flow3" / "issues" / "1.md").write_text("# Ticket 1\n\nBody.\n")
        self.repo = repoconfig.repo_name(self.proj)
        call(["doctor", "--repo-root", str(self.proj)])
        _, self.setup = call(["run", "1", "--repo-root", str(self.proj)])
        self.flow = FlowDir.find(self.repo, 1)
        wt, branch = TMP / (name + "-wt"), "flow3/1-ticket-1"
        gitops.create_worktree(self.proj, wt, branch, "origin/main")
        for key, value in (("worktree", str(wt)), ("branch", branch), ("base", "main")):
            self.flow.set(key, value)
        (wt / "x.txt").write_text("x\n")
        gitops.commit_all(wt, "Issue #1: Ticket 1")
        gitops.push(wt, branch)
        self.provider = context.build(self.flow).provider
        pr = self.provider.open_pr(branch, "main", "Ticket 1", "body\n\nCloses #1")
        self.pr = pr.number
        self.flow.set("pr", pr.number)
        self.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Ticket 1", "head": gitops.head_sha(wt)})

    def set_main(self, red):
        tip = sh(["git", "rev-parse", "main"], self.origin)
        state = {"last_green": tip}
        if red:
            state["red"] = {"tip": tip, "suspects": ["x 1"], "merges": 1}
        path = mainsweep.state_path(self.proj)
        assert path is not None
        mainsweep.write_state(path, state)

    def merged(self):
        files = sh(["git", "ls-tree", "-r", "--name-only", "main"], self.origin).split()
        return self.provider.pr_state(self.pr) == "merged" and "x.txt" in files

    def status(self):
        return self.flow.flow_state().status


# -- approved, then main turns red ---------------------------------------------------------------
box = Box("turns-red")
h.test_result("setup: the ticket is at the merge gate", box.status() == "merge_gate", box.setup)
BEFORE_MERGE.append(lambda: box.set_main(red=True))
_, text = call(["merge", "1", "--repo", box.repo, "--merge", "--wait"])
h.test_result("setup: the approval was accepted and the merge stage started", not BEFORE_MERGE, text)
h.test_result("a flow approved before main turned red does not merge",
              not box.merged() and box.status() != "done", text)

box.set_main(red=False)
rc, text = call(["resume", box.repo, "1"])
h.test_result("it merges on resume once main is green",
              rc == 0 and box.merged() and box.status() == "done", text)

# -- approved with --while-red -------------------------------------------------------------------
box = Box("while-red")
box.set_main(red=True)
rc, text = call(["merge", "1", "--repo", box.repo, "--merge", "--while-red", "--wait"])
h.test_result("an approval given with --while-red still merges",
              rc == 0 and box.merged() and box.status() == "done", text)

h.summarize_and_exit()
