#!/usr/bin/env python3
"""
Epic groups across a split parent that becomes an epic (#1145): the parts stay in the outer live epic's group,
through nested splits, both before and after the parent requires its parts.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-epic-split-parent-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import epic_matcher, epic_rulings as er, split_record, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402

h = Harness("Flow v3 epic groups for split parents that become epics")

# UNRELATED and OUTER sit either side of PARENT, so "lowest number wins" cannot pass for following split parents.
UNRELATED, PARENT, KID_A, KID_B, SUB_A, SUB_B, OUTER = 5, 10, 11, 12, 21, 22, 50


def record_split(repo, parent, kids):
    split_record.write(repo, {
        "parent": parent, "parent_flow": "flow-%d" % parent, "group_id": "epic-%d" % parent,
        "children": [{"number": n, "title": "Part %d" % n, "depends_on": None} for n in kids],
        "decided_text": {}, "rulings": [], "directions": []})


def become_epic(repo, parent, kids):
    tickets.add(repo, parent, "Split %d" % parent, requires=kids, kind="epic")


def check(label, repo, grouped, split_ids):
    """`grouped`: issue -> the epic whose group it is in. `split_ids`: split parent -> that same for its split."""
    got = {n: (er.group_of(repo, n) or {}) for n in grouped}
    got_ids = {n: (d.get("id"), d.get("epic")) for n, d in got.items()}
    h.test_result("%s: group_of" % label,
                  got_ids == {n: ("epic-%d" % e, e) for n, e in grouped.items()}, str(got_ids))
    written = {n: er.split_group_id(repo, n) for n in split_ids}
    h.test_result("%s: split_group_id" % label,
                  written == {n: "epic-%d" % e for n, e in split_ids.items()}, str(written))


# An outer live epic requires the split parent: every part, at any depth, is in the outer group.
repo = "split-parent-outer"
tickets.add(repo, OUTER, "Outer", requires=[PARENT], kind="epic")
record_split(repo, PARENT, [KID_A, KID_B])
record_split(repo, KID_A, [SUB_A, SUB_B])
grouped = {KID_A: OUTER, KID_B: OUTER, SUB_A: OUTER, SUB_B: OUTER}
split_ids = {PARENT: OUTER, KID_A: OUTER}
check("outer epic, before the parent is an epic", repo, grouped, split_ids)
become_epic(repo, PARENT, [KID_A, KID_B])
check("outer epic, parent is an epic", repo, grouped, split_ids)
become_epic(repo, KID_A, [SUB_A, SUB_B])
check("outer epic, parent and part are epics", repo, grouped, split_ids)

# With no outer epic the parts are in the parent's own group.
repo = "split-parent-solo"
record_split(repo, PARENT, [KID_A, KID_B])
grouped, split_ids = {KID_A: PARENT, KID_B: PARENT}, {PARENT: PARENT}
check("no outer epic, before the parent is an epic", repo, grouped, split_ids)
become_epic(repo, PARENT, [KID_A, KID_B])
check("no outer epic, parent is an epic", repo, grouped, split_ids)

# A part an unrelated epic owns keeps that epic.
repo = "split-parent-unrelated"
tickets.add(repo, OUTER, "Outer", requires=[PARENT], kind="epic")
tickets.add(repo, UNRELATED, "Unrelated", requires=[KID_B], kind="epic")
record_split(repo, PARENT, [KID_A, KID_B])
grouped = {KID_A: OUTER, KID_B: UNRELATED}
check("unrelated owner, before the parent is an epic", repo, grouped, {PARENT: OUTER})
become_epic(repo, PARENT, [KID_A, KID_B])
check("unrelated owner, parent is an epic", repo, grouped, {PARENT: OUTER})


def members(repo, epic):
    doc = er.group_doc(repo, epic) or {}
    return sorted(int(t["issue"]) for t in doc.get("tickets") or [])


# The outer epic's member list holds the split parent and every part at any depth, before and after each becomes
# an epic, so Tower's sweep and the siblings see them.
repo = "split-parent-members"
tickets.add(repo, OUTER, "Outer", requires=[PARENT], kind="epic")
record_split(repo, PARENT, [KID_A, KID_B])
record_split(repo, KID_A, [SUB_A, SUB_B])
everyone = [PARENT, KID_A, KID_B, SUB_A, SUB_B]
h.test_result("outer members before the parent is an epic", members(repo, OUTER) == everyone,
              str(members(repo, OUTER)))
become_epic(repo, PARENT, [KID_A, KID_B])
h.test_result("outer members, parent is an epic", members(repo, OUTER) == everyone, str(members(repo, OUTER)))
become_epic(repo, KID_A, [SUB_A, SUB_B])
h.test_result("outer members, parent and part are epics", members(repo, OUTER) == everyone,
              str(members(repo, OUTER)))
h.test_result("outer group_of lists the parts",
              sorted(int(t["issue"]) for t in (er.group_of(repo, KID_A) or {}).get("tickets") or [])
              == everyone, "")
h.test_result("epic_matcher accepts the nested parts under the outer epic",
              all(epic_matcher._member(repo, "epic-%d" % OUTER, n) for n in [KID_A, KID_B, SUB_A, SUB_B]), "")

# A part that is done is left out of the member list.
repo = "split-parent-done-part"
tickets.add(repo, OUTER, "Outer", requires=[PARENT], kind="epic")
record_split(repo, PARENT, [KID_A, KID_B])
tickets.add(repo, KID_B, "Part %d" % KID_B, requires=[])
tickets.set_state(repo, KID_B, "done")
h.test_result("a done part is left out of the outer members", members(repo, OUTER) == [PARENT, KID_A],
              str(members(repo, OUTER)))

# Writer and reader agree when a split part is itself an epic under a split parent that no epic requires.
repo = "split-parent-unowned-middle"
tickets.add(repo, OUTER, "Outer", requires=[PARENT], kind="epic")
record_split(repo, PARENT, [KID_A])
record_split(repo, KID_A, [SUB_A])
become_epic(repo, KID_A, [SUB_A])
h.test_result("unowned middle: split_group_id of the part is the outer epic",
              er.split_group_id(repo, KID_A) == "epic-%d" % OUTER, er.split_group_id(repo, KID_A))
h.test_result("unowned middle: group_of of the child is the outer epic",
              (er.group_of(repo, SUB_A) or {}).get("id") == "epic-%d" % OUTER, str(er.group_of(repo, SUB_A)))

# A ticket the epic parent requires that is not one of its split parts stays in the parent's group.
X = 30
repo = "split-parent-extra-requirement"
tickets.add(repo, OUTER, "Outer", requires=[PARENT], kind="epic")
record_split(repo, PARENT, [KID_A, KID_B])
become_epic(repo, PARENT, [KID_A, KID_B, X])
h.test_result("a non-part requirement of a split epic parent stays in the parent's group",
              (er.group_of(repo, X) or {}).get("id") == "epic-%d" % PARENT, str(er.group_of(repo, X)))

# The sweep sees a parked card in a split part once the outer epic's ledger has a ruling it has not seen.
repo = "split-parent-sweep"
tickets.add(repo, OUTER, "Outer", requires=[PARENT], kind="epic")
record_split(repo, PARENT, [KID_A, KID_B])
record_split(repo, KID_A, [SUB_A, SUB_B])
become_epic(repo, PARENT, [KID_A, KID_B])
for n in (KID_B, SUB_A):
    flow = FlowDir.create(repo, n, "Part %d" % n, TMP)
    flow.set_flow_state(FlowState(status="waiting_human"))
    (flow.path / "questions.json").write_text(json.dumps(
        {"status": "open", "cards": [{"id": "q1", "status": "open", "decision": "Which?"}]}))
doc = er.group_doc(repo, OUTER) or {}
h.test_result("with no ruling no split part is unchecked", epic_matcher.unchecked(doc) == [],
              str(epic_matcher.unchecked(doc)))
er.state_rule(doc, "Keep it small")
h.test_result("a new outer ruling leaves the parked split parts unchecked",
              epic_matcher.unchecked(doc) == [KID_B, SUB_A], str(epic_matcher.unchecked(doc)))

h.summarize_and_exit()
