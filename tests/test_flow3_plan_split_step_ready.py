#!/usr/bin/env python3
"""Tests for the split readiness check (#1144): after the human chooses split, a fresh call (no resumed session,
no parent plan text outside the ticket bodies) looks for gaps in the tickets before they are filed. No real model
is called: the fake claude binary answers. The provider is the local one."""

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
TMP = Path(temp_dir(prefix="flow3-split-ready-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, heal, plan_split, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan, plan_split_step, worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 plan split readiness")

PLAN_MARK = "ZQ-PARENT-DECISION"
WHY_MARK = "WHY-PARENT-ONLY"
ANSWER_MARK = "ANSWER-WEEKLY-CADENCE"


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


_COUNTER = [700]


def make_ctx(confirm=False):
    """A sandbox repo with a local-provider issue, a flow and a ready worktree."""
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    text = ("provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: %s}\n"
            % ("true" if confirm else "false"))
    (clone / ".claude" / "flow.yaml").write_text(text)
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(text)
    (clone / "README.md").write_text("hi\n")
    (clone / "docs").mkdir()
    (clone / "docs" / "principles.md").write_text(
        "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\nSpirit: One place to fix.\n"
        "Revisit if: The helper does not fit.\n")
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


def script(calls, default=None):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    doc = {"calls": calls}
    if default is not None:
        doc["default"] = default
    SCRIPT.write_text(json.dumps(doc))


def invocations(role=None):
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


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
                           "home": "tests/test_m1.py"}],
            "settled": [{"question": PLAN_MARK, "chosen": "Settled in the parent", "basis": "detail"}]}


SPLIT = {"tickets": [
    {"title": "Split A", "summary": "The first half.", "units": ["u1", "u2", "u3"], "after": [], "tests": ["t1"]},
    {"title": "Split B", "summary": "The second half.", "units": ["u4", "u5"], "after": [0], "tests": []},
    {"title": "Split C", "summary": "The last part.", "units": ["u6"], "after": [1], "tests": []},
], "why": WHY_MARK}

GAP = {"ticket": 0, "question": {
    "id": "cadence", "question": "How often does Split A run?", "context": "The body does not say.",
    "options": [{"id": "weekly", "label": ANSWER_MARK, "consequence": "Runs once a week."},
                {"id": "daily", "label": "Daily", "consequence": "Runs every day."}],
    "recommended": "weekly", "kind": "detail", "reversible": True}}


def ready_call(output=None, **extra):
    e = {"role": "plan_split_ready"}
    if output is not None:
        e["output"] = output
    e.update(extra)
    return e


def run_calls():
    """The plan stage up to the split proposal; the readiness call is added by each test."""
    scouts = [{"role": "north_star_scout", "label": lens,
               "output": {"sources_read": ["docs/principles.md"], "unreadable": [], "related": []}}
              for lens in ("adrs", "docs")]
    return ([{"role": "plan_selector", "output": {"stakes": {"summary": "S", "level": "low"},
                                                  "experts": [{"name": n, "why": "w"}
                                                              for n in ("Rachel", "Tara TypeSafe", "Uncle Bob")]}}]
            + scouts + [{"role": "plan_synthesis", "output": {"status": "done", "plan": big_plan(6)}},
                        {"role": "plan_auditor", "output": {"verdict": "pass"}},
                        {"role": "plan_split", "output": SPLIT}])


def stop_of(fn):
    try:
        fn()
    except FlowStop as exc:
        return exc
    return None


def journal(ctx):
    p = ctx.flow.path / "journal.md"
    return p.read_text() if p.exists() else ""


def issue_text(ctx, n):
    return (ctx.provider.data / "issues" / ("%d.md" % n)).read_text()


class NoCard:
    def __init__(self):
        self.asked = []

    def __call__(self, ctx, d, qs, tag, source_role, session):
        self.asked.append(tag)
        d["waiting"] = tag
        return None


# ---- T5: a scripted gap becomes a card; the answer lands in the affected body ------------------------------
ctx = make_ctx()
script(run_calls(), default={"output": {"advice": ["x"]}})
plan.run(ctx)
questions.apply_reply(ctx, "%s: split" % plan_split.SPLIT_ID)
script([ready_call({"gaps": [GAP]})], default={"output": {"advice": ["x"]}})
res = plan.run(ctx)
ready = invocations("plan_split_ready")
cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
ids = [c["id"] for c in cards]
waiting = ctx.flow.data("plan").get("waiting")
h.test_result("split readiness: a fresh call, with none of the parent plan's own text in the prompt",
              len(ready) == 1 and not ready[0]["resume"] and "Part 6" in ready[0]["prompt"]
              and PLAN_MARK not in ready[0]["prompt"] and WHY_MARK not in ready[0]["prompt"],
              repr([(r["resume"], r["prompt"][-300:]) for r in ready]))
h.test_result("split readiness: a scripted gap waits as a must_ask card under 'split_ready'",
              res.kind == "needs_human" and waiting == "split_ready" and len(ids) == 1
              and ids[0].startswith("split-ready-") and cards[0].get("must_ask") is True
              and not ctx.provider.sub_issues(ctx.issue), repr((res, waiting, cards)))
questions.apply_reply(ctx, "%s: weekly" % ids[0])
script([], default={"output": {"advice": ["x"]}})
stop = stop_of(lambda: plan.run(ctx))
kids = ctx.provider.sub_issues(ctx.issue)
h.test_result("split readiness: the answer is filed in the affected ticket's body and the choice stays split",
              stop is not None and stop.cls == "split" and len(kids) == 3
              and ANSWER_MARK in issue_text(ctx, kids[0]) and ANSWER_MARK not in issue_text(ctx, kids[2])
              and ctx.flow.data("plan")["split"]["choice"] == "split" and invocations("plan_split_ready") == [],
              repr((stop, kids)))

# ---- T6: no usable output files unchecked; an empty gaps list files with no card ------------------------------
for label, entry, default, unchecked in (
        ("no usable output", ready_call(mode="no_output"), {"role": "plan_split_ready", "mode": "no_output"}, True),
        ("an empty gaps list", ready_call({"gaps": []}), None, False)):
    ctx = make_ctx()
    d = {"syn": {"status": "done", "plan": big_plan(6), "questions": []}, "session": "SYN-SESSION",
         "split": {"proposal": SPLIT, "choice": "split"}}
    script([entry], default=default)
    settle = NoCard()
    stop = stop_of(lambda: plan_split_step.check(ctx, d, settle, lambda dd: ctx.flow.set_data("plan", dd)))
    h.test_result("split readiness: %s still files the tickets %s" % (label, "and says they were not checked" if unchecked
                                                                      else "without a card"),
                  stop is not None and stop.cls == "split" and len(ctx.provider.sub_issues(ctx.issue)) == 3
                  and settle.asked == [] and ("not checked" in stop.reason) == unchecked
                  and (not unchecked or "checked" in journal(ctx).lower()), repr((stop, settle.asked)))

heal._sleep, runner._sleep = _REAL_SLEEPS  # type: ignore[assignment]
h.summarize_and_exit()
