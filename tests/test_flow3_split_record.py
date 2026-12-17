#!/usr/bin/env python3
"""Tests for reading a damaged or partial split record (#1144): every field is checked or defaulted, and a record
with no usable `parent` reads as None instead of raising in the group lookups."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-split-read-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import epic_rulings, split_record, tickets  # noqa: E402

h = Harness("Flow v3 split record reading")

REPO = "demo"


def put(parent, data):
    path = tickets.repo_dir(REPO) / "splits" / ("%d.json" % parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


child = {"number": 11, "title": "A", "depends_on": []}
put(10, {"children": [child]})
h.test_result("a record with no 'parent' reads as None, though the file exists",
              split_record.read(REPO, 10) is None and split_record.exists(REPO, 10))
h.test_result("a record with no 'parent' does not break the group lookup",
              epic_rulings.group_of(REPO, 11) is None and epic_rulings.group_of(REPO, 10) is None)

put(20, {"parent": 21, "children": [child]})
h.test_result("a record naming another parent reads as None", split_record.read(REPO, 20) is None)

put(30, {"parent": 30, "children": [dict(child, number=31)], "rulings": "x", "directions": 4, "decided_text": []})
rec = split_record.read(REPO, 30)
h.test_result("wrongly typed lists and mappings are defaulted",
              rec is not None and rec["rulings"] == [] and rec["directions"] == [] and rec["decided_text"] == {},
              repr(rec))

h.summarize_and_exit()
