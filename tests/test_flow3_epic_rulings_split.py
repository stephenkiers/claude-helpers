#!/usr/bin/env python3
"""
Epic rulings for split tickets: a child of a split parent is in the split group `epic-<parent>` (or in the
parent's own epic group), and `backfill` copies the parent's answers into the ledger once.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-epic-split-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import epic_rulings as er, split_record, tickets  # noqa: E402

h = Harness("Flow v3 epic rulings for split tickets")

PARENT, KID_A, KID_B, EPIC = 10, 11, 12, 50


def record_split(repo):
    split_record.write(repo, {
        "parent": PARENT, "parent_flow": "flow-10", "group_id": "epic-%d" % PARENT,
        "children": [{"number": KID_A, "title": "A", "depends_on": None},
                     {"number": KID_B, "title": "B", "depends_on": [KID_A]}],
        "decided_text": {}, "rulings": [], "directions": []})


def inherited(qid, option, text):
    return {"parent": PARENT, "question_id": qid, "stage": "plan", "kind": "architecture",
            "question": "Which %s?" % qid, "options": [{"id": option, "label": text}],
            "option_id": option, "answer_text": text, "reason": "", "source": "human"}


# A child whose parent is in no epic gets the split group.
solo = "split-solo"
record_split(solo)
doc = er.group_of(solo, KID_A)
h.test_result("a child of a split parent with no epic is in the split group epic-<parent>",
              bool(doc) and doc["id"] == "epic-10" and doc["epic"] == PARENT and doc.get("split") is True
              and doc["repo"] == solo and sorted(t["issue"] for t in doc["tickets"]) == [PARENT, KID_A, KID_B], str(doc))
h.test_result("an issue in no split and no epic has no group", er.group_of(solo, 99) is None, "")

# A child whose parent has a live epic owner is in the parent's epic group.
owned = "split-owned"
record_split(owned)
tickets.add(owned, EPIC, "Epic", requires=[PARENT], kind="epic")
doc = er.group_of(owned, KID_A)
h.test_result("a child of a split parent in a live epic is in that epic's group",
              bool(doc) and doc["id"] == "epic-%d" % EPIC and doc["epic"] == EPIC and not doc.get("split"), str(doc))

# backfill adds each answer once.
rows = [inherited("q1", "wood", "Wood"), inherited("q2", "brick", "Brick")]
first = er.backfill(solo, "epic-10", "flow-11", KID_A, rows)
second = er.backfill(solo, "epic-10", "flow-11", KID_A, rows)
active = er.active_rulings(er.read_rulings(solo, "epic-10"))
h.test_result("backfill adds each answer once across two calls",
              (first, second) == (2, 0) and len(active) == 2
              and sorted(r["question_id"] for r in active) == ["q1", "q2"], "%s %s %s" % (first, second, active))

h.summarize_and_exit()
