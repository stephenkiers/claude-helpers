#!/usr/bin/env python3
"""Tests for the filing half of the split (#1144 T8): after a full split the filed rows carry the issue numbers
each ticket depends on, the split record lists the children, and filing twice leaves one ruling per parent human
answer in the group ledger. No real model is called. The provider is the local one."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-split-record-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, epic_rulings, principles, questions, repoconfig, split_record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan_split_step, worktree  # noqa: E402
from scripts.flow3.types import Answer, FlowStop  # noqa: E402

h = Harness("Flow v3 plan split record")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_ctx(issue=1301):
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

OPTIONS = [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]


def stop_of(fn):
    try:
        fn()
    except FlowStop as exc:
        return exc
    return None


ctx = make_ctx()
fake = SimpleNamespace(flow=SimpleNamespace(name=ctx.flow.name), issue=ctx.issue)
for qid in ("q-one", "q-two"):
    card = {"decision": "Question %s?" % qid, "kind": "behaviour", "themes": [], "options": OPTIONS}
    principles.append_decision(ctx.repo, questions._decision_row(
        fake, "plan", card, Answer(qid, "yes", "Yes", "human", reason="my call")))

d = {"syn": {"status": "done", "plan": big_plan(6), "questions": []}, "session": "S",
     "split": {"proposal": SPLIT, "choice": "split"}}
save = lambda dd: ctx.flow.set_data("plan", dd)  # noqa: E731
stop = stop_of(lambda: plan_split_step.file_and_stop(ctx, d, save))
again = dict(ctx.flow.data("plan"))
again["split"] = {k: v for k, v in again["split"].items() if k != "done"}  # so the record and backfill really run again
stop2 = stop_of(lambda: plan_split_step.file_and_stop(ctx, again, save))

filed = d["split"]["filed"]
nums = [r["number"] for r in filed]
h.test_result("the split files three tickets and stops", stop is not None and len(nums) == 3 and stop2 is not None,
              repr((stop, filed)))
a, b, c = nums
h.test_result("filed rows carry depends_on as issue numbers matching each ticket's after",
              [r.get("depends_on") for r in filed] == [[], [a], [b]], repr(filed))
h.test_result("get_issue on each filed child returns exactly those numbers",
              [ctx.provider.get_issue(n).depends_on for n in nums] == [(), (a,), (b,)])

rec = split_record.read(ctx.repo, ctx.issue)
h.test_result("the split record lists the children with their titles and dependencies",
              rec is not None and [(x["number"], x["title"], x["depends_on"]) for x in rec["children"]]
              == [(a, "Split A", []), (b, "Split B", [a]), (c, "Split C", [b])], repr(rec))
h.test_result("parent_of finds the record from a child",
              (split_record.parent_of(ctx.repo, b) or {}).get("parent") == ctx.issue)

rows = epic_rulings.active_rulings(epic_rulings.read_rulings(ctx.repo, "epic-%d" % ctx.issue))
ids = sorted(str(r.get("question_id")) for r in rows)
h.test_result("filing twice leaves one ruling per parent human answer in the group ledger",
              ids == ["q-one", "q-two"], repr(rows))


def test_failed_record_write():
    """A record that cannot be saved stops the flow as 'human'; a resume saves it and files nothing twice."""
    ctx = make_ctx(1302)
    d = {"syn": {"status": "done", "plan": big_plan(6), "questions": []}, "session": "S",
         "split": {"proposal": SPLIT, "choice": "split"}}
    save = lambda dd: ctx.flow.set_data("plan", dd)  # noqa: E731
    real = split_record.write

    def broken(repo, rec):
        raise OSError("disk is full")

    split_record.write = broken
    try:
        stop = stop_of(lambda: plan_split_step.file_and_stop(ctx, d, save))
    finally:
        split_record.write = real
    h.test_result("a failed record write stops as 'human', names the failure and leaves the split not done",
                  stop is not None and stop.cls == "human" and "disk is full" in str(stop)
                  and not ctx.flow.data("plan")["split"].get("done"), repr(stop))
    stop = stop_of(lambda: plan_split_step.file_and_stop(ctx, dict(ctx.flow.data("plan")), save))
    titles = [i.title for i in ctx.provider.list_open(200) if i.title.startswith("Split ")]
    h.test_result("the resume writes the record, stops as 'split' and files no ticket twice",
                  stop is not None and stop.cls == "split" and split_record.read(ctx.repo, ctx.issue) is not None
                  and sorted(titles) == ["Split A", "Split B", "Split C"], repr((stop, titles)))


def test_proposal_without_tests_is_filed():
    """A proposal that omits `tests` is not taken for a legacy one: the parked card's 'split' answer files it."""
    ctx = make_ctx(1303)
    plan = dict(big_plan(6), test_spec=[], untestable_reason="nothing to test")
    proposal = {"tickets": [{k: v for k, v in t.items() if k != "tests"} for t in SPLIT["tickets"]], "why": "w"}
    d = {"syn": {"status": "done", "plan": plan, "questions": []}, "session": "S"}
    save = lambda dd: ctx.flow.set_data("plan", dd)  # noqa: E731
    cards = []

    def settle(c, dd, qs, tag, role, session):
        cards.extend(q["id"] for q in qs)
        return None

    real_ask, real_ready = plan_split_step._ask_model, plan_split_step._ready_output
    plan_split_step._ask_model = lambda c, dd, prompt, label: proposal
    plan_split_step._ready_output = lambda c, prompt: {"gaps": []}
    try:
        parked = plan_split_step.check(ctx, d, settle, save)
        plan_split_step.take_answer(ctx, d, {"plan-split": Answer("plan-split", "split", "Split", "human")}, save)
        stop = stop_of(lambda: plan_split_step.check(ctx, d, settle, save))
    finally:
        plan_split_step._ask_model, plan_split_step._ready_output = real_ask, real_ready
    h.test_result("a proposal without `tests` is filed after the split answer, with no second split card",
                  parked is not None and stop is not None and stop.cls == "split" and cards == ["plan-split"],
                  repr((parked, stop, cards)))


def test_split_child_split_again_carries_answers():
    """A child split again carries its parent's rulings and directions, without sibling gaps or its own edit card."""
    ctx = make_ctx(1304)

    def ruling(qid, question, answer, source):
        return {"parent": 7000, "question_id": qid, "stage": "plan", "kind": "behaviour", "question": question,
                "options": [], "option_id": "", "answer_text": answer, "reason": "", "source": source}

    split_record.write(ctx.repo, {
        "parent": 7000, "parent_flow": "f", "group_id": "epic-7000",
        "children": [{"number": ctx.issue, "title": "Me", "depends_on": []},
                     {"number": 9999, "title": "Sibling", "depends_on": []}],
        "decided_text": {}, "directions": ["GRAND-DIRECTION"],
        "rulings": [ruling("q-old", "Old question?", "GRAND-ANSWER", "human"),
                    ruling("split-ready-0-1", "Mine?", "MY-GAP", "gap"),
                    ruling("split-ready-1-1", "Theirs?", "SIBLING-GAP", "gap")]})
    card = {"decision": "Which list?", "kind": "behaviour", "themes": [], "options": OPTIONS}
    fake = SimpleNamespace(flow=SimpleNamespace(name=ctx.flow.name), issue=ctx.issue)
    principles.append_decision(ctx.repo, questions._decision_row(
        fake, "plan", card, Answer("plan-inherit-edit", "yes", "EDIT-CARD-ANSWER", "human")))
    d = {"syn": {"status": "done", "plan": big_plan(6), "questions": []}, "split": {"proposal": SPLIT},
         "inherited": {"parent": 7000, "choice": "saved"}}
    tickets, rows = plan_split_step._compose(ctx, d)
    bodies = [t["body"] for t in tickets]
    h.test_result("a child split again passes on its parent's answers and directions to every ticket",
                  all(x in b for b in bodies for x in ("GRAND-ANSWER", "GRAND-DIRECTION", "MY-GAP")), bodies[0])
    h.test_result("it passes on no sibling gap answer and not its own edited-section choice",
                  not any("SIBLING-GAP" in b or "Which list?" in b for b in bodies)
                  and "plan-inherit-edit" not in [r["question_id"] for r in rows], repr(rows))


test_failed_record_write()
test_proposal_without_tests_is_filed()
test_split_child_split_again_carries_answers()

h.summarize_and_exit()
