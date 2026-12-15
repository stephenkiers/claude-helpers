#!/usr/bin/env python3
"""Tests for resuming a split filing after a failure (#1144): when create_issue fails on ticket 2 and the flow
resumes, the readiness check is not run again, no card is raised, and tickets 2 and 3 are filed with exactly
the bodies saved before the failure. No real model is called: the fake claude binary answers."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-split-resume-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, heal, repoconfig, runner  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan_split_step, worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 plan split resume")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_ctx(issue=900):
    """A sandbox repo with a local-provider issue, a flow and a ready worktree."""
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    text = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: false}\n"
    (clone / ".claude" / "flow.yaml").write_text(text)
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(text)
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Big ticket\n\n\nAdd many things.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Big ticket", clone)
    ctx = context.build(flow)
    worktree.run(ctx)
    return ctx


def big_plan(n=6):
    units = []
    for i in range(1, n + 1):
        u = {"id": "u%d" % i, "title": "Part %d" % i, "files": ["src/m%d.py" % i], "steps": ["do it"],
             "acceptance": ["c1"]}
        if i > 1:
            u["after"] = ["u%d" % (i - 1)]
        units.append(u)
    return {"goal": "Add many things", "non_goals": [], "acceptance_criteria": [{"id": "c1", "text": "It works"}],
            "units": units, "interfaces": [],
            "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_m1.py",
                           "home": "tests/test_m1.py"}]}


SPLIT = {"tickets": [
    {"title": "Split A", "summary": "The first half.", "units": ["u1", "u2", "u3"], "after": [], "tests": ["t1"]},
    {"title": "Split B", "summary": "The second half.", "units": ["u4", "u5"], "after": [0], "tests": []},
    {"title": "Split C", "summary": "The last part.", "units": ["u6"], "after": [1], "tests": []},
], "why": "Each half ships alone."}


def ready_calls():
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if r["role"] == "plan_split_ready"]


class Settle:
    def __init__(self):
        self.asked = []

    def __call__(self, ctx, d, qs, tag, source_role, session):
        self.asked.append(tag)
        d["waiting"] = tag
        return None


def stop_of(fn):
    try:
        fn()
    except FlowStop as exc:
        return exc
    return None


ctx = make_ctx()
for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
    if p.exists():
        p.unlink()
SCRIPT.write_text(json.dumps({"calls": [{"role": "plan_split_ready", "output": {"gaps": []}}],
                              "default": {"output": {"advice": ["x"]}}}))
d = {"syn": {"status": "done", "plan": big_plan(6), "questions": []}, "session": "SYN-SESSION",
     "split": {"proposal": SPLIT, "choice": "split"}}
save = lambda dd: ctx.flow.set_data("plan", dd)  # noqa: E731
real_create = ctx.provider.create_issue
bodies = {}
failed = []


def flaky_create(title, body, depends_on=()):
    bodies.setdefault(title, []).append(body)
    if title == "Split B" and not failed:
        failed.append(title)
        raise ProviderError("HTTP 502")
    return real_create(title, body, depends_on=depends_on)


ctx.provider.create_issue = flaky_create  # type: ignore[method-assign]
settle1 = Settle()
stop1 = stop_of(lambda: plan_split_step.check(ctx, d, settle1, save))
calls_before = len(ready_calls())

# The plan changes before the resume: only bodies saved before the failure can match what is filed.
d2 = dict(ctx.flow.data("plan"))
changed = json.loads(json.dumps(d2["syn"]["plan"]))
for u in changed["units"]:
    u["title"] += " CHANGED-AFTER-FAILURE"
d2["syn"] = dict(d2["syn"], plan=changed)
settle2 = Settle()
stop2 = stop_of(lambda: plan_split_step.check(ctx, d2, settle2, save))

h.test_result("create fails on ticket 2: an environment stop, after one readiness call",
              stop1 is not None and stop1.cls == "environment" and calls_before == 1, repr((stop1, calls_before)))
h.test_result("resume: the readiness call count stays the same and no card is raised",
              len(ready_calls()) == calls_before and settle1.asked == [] and settle2.asked == [],
              repr((len(ready_calls()), settle1.asked, settle2.asked)))
h.test_result("resume: ticket 2 is filed with the body it failed with, and ticket 3 with the body saved earlier",
              stop2 is not None and stop2.cls == "human"
              and len(bodies.get("Split B", [])) == 2 and bodies["Split B"][0] == bodies["Split B"][1]
              and len(bodies.get("Split C", [])) == 1 and "CHANGED-AFTER-FAILURE" not in bodies["Split C"][0]
              and "CHANGED-AFTER-FAILURE" not in bodies["Split B"][1], repr((stop2, bodies)))

heal._sleep, runner._sleep = _REAL_SLEEPS  # type: ignore[assignment]
h.summarize_and_exit()
