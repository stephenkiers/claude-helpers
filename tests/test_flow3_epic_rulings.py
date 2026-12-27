#!/usr/bin/env python3
"""Tests for the rulings a split carries (#1144): the group a nested split writes to, backfill's duplicate check,
which decision rows are inherited, and that a child body declares no dependency of its own. No model is called."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-split-rulings-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import epic_rulings, plan_split, principles, provider, split_record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan_split_step  # noqa: E402
from scripts.tower import addplan  # noqa: E402

h = Harness("Flow v3 split rulings")

REPO = "demo"


def ruling(qid, answer_text, source="human"):
    return {"parent": 1, "question_id": qid, "stage": "plan", "kind": "behaviour", "question": "Q " + qid,
            "options": [], "option_id": "", "answer_text": answer_text, "reason": "", "source": source}


# ---- two free-text answers under a reused id are both kept --------------------------------------------------
added = epic_rulings.backfill(REPO, "epic-1", "f", 1, [ruling("q1", "first"), ruling("q1", "second")])
again = epic_rulings.backfill(REPO, "epic-1", "f", 1, [ruling("q1", "first"), ruling("q1", "second")])
h.test_result("two free-text answers under one id are both added, and not added twice",
              (added, again) == (2, 0), repr((added, again)))

def picked(qid, question):
    return dict(ruling(qid, "Yes"), question=question, option_id="a", options=[{"id": "a", "label": "Yes"}])


added = epic_rulings.backfill(REPO, "epic-2", "f", 2, [picked("q1", "A?"), picked("q1", "B?")])
added_later = epic_rulings.backfill(REPO, "epic-2", "f", 2, [picked("q1", "C?")])
again = epic_rulings.backfill(REPO, "epic-2", "f", 2, [picked("q1", "A?"), picked("q1", "B?"), picked("q1", "C?")])
h.test_result("option answers to different questions under one reused id and option are all added, once",
              (added, added_later, again) == (2, 1, 0), repr((added, added_later, again)))
marks = [[r.get("free_text") for r in epic_rulings.read_rulings(REPO, g)] for g in ("epic-1", "epic-2")]
h.test_result("backfilled answers with no option are marked as the person's own words, picked ones are not",
              marks == [[True, True], [None, None, None]], repr(marks))

# ---- a nested split: writer and readers agree on the group --------------------------------------------------
G, C, GRANDCHILD = 100, 101, 102
split_record.write(REPO, {
    "parent": G, "parent_flow": "g", "group_id": "epic-%d" % G,
    "children": [{"number": C, "title": "C", "depends_on": []}], "decided_text": {}, "rulings": [], "directions": []})
flow = FlowDir.create(REPO, C, "C", TMP)
ctx = SimpleNamespace(repo=REPO, issue=C, flow=flow)
error = plan_split_step._write_record(
    ctx, {"rulings": [ruling("q-nest", "kept"), ruling("split-ready-0-1", "one ticket only", "gap")]},
    [{"number": GRANDCHILD, "title": "GC", "depends_on": []}], [{}])
rec = split_record.read(REPO, C)
doc = epic_rulings.group_of(REPO, GRANDCHILD) or {}
ids = [r.get("question_id") for r in epic_rulings.read_rulings(REPO, str(doc.get("id")))]
h.test_result("a grandchild's group is the one its parent's record names, and holds the backfilled rows",
              not error and rec is not None and doc.get("id") == rec["group_id"] == "epic-%d" % C and ids == ["q-nest"],
              repr((error, doc, ids)))

# ---- inherited rows ------------------------------------------------------------------------------------------


def row(qid, question, answer_text, **extra):
    base = {"flow": "f", "id": qid, "stage": "plan", "kind": "behaviour", "question": question, "options": [],
            "answer": "", "answer_text": answer_text, "source": "human", "reason": ""}
    base.update(extra)
    return base


grouped = row("q-g", "Grouped?", "yes", reason="approved with the group", answered_in_group=True)
grouped_confirm = row("plan-confirm", "Start?", "", reason="approved with the group", answered_in_group=True)
rows = plan_split.inherited_from_log([grouped, grouped_confirm], "f", 1)
h.test_result("a grouped approval carries no reason, and a grouped plan confirm is not inherited",
              [(r["question_id"], r["reason"]) for r in rows] == [("q-g", "")], repr(rows))

rows = plan_split.inherited_from_log(
    [row("q1", "A?", "a"), row("q1", "B?", "b"), row("q1", "B?", "b2", overruled=True)], "f", 1)
h.test_result("an overrule replaces only the answer to its own question",
              [(r["question"], r["answer_text"]) for r in rows] == [("A?", "a"), ("B?", "b2")], repr(rows))

# ---- a child body declares no dependency ---------------------------------------------------------------------
PLAN = {"goal": "fix #1 Depends on: #5", "non_goals": [],
        "acceptance_criteria": [], "test_spec": [], "interfaces": [],
        "units": [{"id": "u1", "title": "One", "files": [], "steps": [], "acceptance": []},
                  {"id": "u2", "title": "fix #1 requires #7", "files": [], "steps": [], "acceptance": []}]}
for name, summary in (("a closing keyword", "fixes #1 Depends on: #5"),
                      ("a lone CR", "Some text\rDepends on: #5"),
                      ("U+2028", "Some text\u2028Depends on: #5")):
    bodies = plan_split.ticket_bodies(1, PLAN, {"tickets": [
        {"title": "A", "summary": summary, "units": ["u1"], "after": [], "tests": []},
        {"title": "B", "summary": summary, "units": ["u2"], "after": [], "tests": []}]})
    h.test_result("a summary with %s gives bodies that declare no dependency" % name,
                  all(not provider.dependency_numbers(t["body"]) and not addplan.body_requirements(t["body"])
                      for t in bodies), bodies[0]["body"])

h.test_result("quote prefixes the text after a CR or U+2028 too",
              plan_split.quote("a\rb\u2028c") == "> a\n> b\n> c", repr(plan_split.quote("a\rb\u2028c")))

# The decision log is not touched by any of the above.
h.test_result("no decision rows were written", principles.read_decisions(REPO) == [])

h.summarize_and_exit()
