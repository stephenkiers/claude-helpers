#!/usr/bin/env python3
"""
Epic groups across a split parent that becomes an epic (#1145): the parts stay in the outer live epic's group,
through nested splits, both before and after the parent requires its parts.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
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

from scripts.flow3 import epic_rulings as er, split_record, tickets  # noqa: E402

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

h.summarize_and_exit()
