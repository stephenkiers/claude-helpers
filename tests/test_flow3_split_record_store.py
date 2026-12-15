#!/usr/bin/env python3
"""Tests for scripts/flow3/split_record.py storage: write/read/parent_of round-trip."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-split-record-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from scripts.flow3 import split_record, tickets  # noqa: E402

REPO = "demo"


def record(parent, children):
    return {
        "parent": parent,
        "parent_flow": "flow-%d" % parent,
        "group_id": "epic-%d" % parent,
        "children": children,
        "decided_text": {},
        "rulings": [],
        "directions": ["keep it small"],
    }


def child(number, deps):
    return {"number": number, "title": "Child %d" % number, "depends_on": deps}


def test_round_trip_and_file_location():
    rec = record(100, [child(101, []), child(102, [101]), child(103, None)])
    split_record.write(REPO, rec)
    assert split_record.read(REPO, 100) == rec
    assert (tickets.repo_dir(REPO) / "splits" / "100.json").is_file()
    assert split_record.read(REPO, 999) is None


def test_parent_of_finds_the_listing_record():
    split_record.write(REPO, record(200, [child(201, []), child(202, [201])]))
    split_record.write(REPO, record(210, [child(211, [])]))
    assert split_record.parent_of(REPO, 202)["parent"] == 200
    assert split_record.parent_of(REPO, 211)["parent"] == 210


def test_parent_of_is_none_for_issue_in_no_record():
    split_record.write(REPO, record(300, [child(301, [])]))
    assert split_record.parent_of(REPO, 300) is None  # the parent is not its own child
    assert split_record.parent_of(REPO, 4040) is None
    assert split_record.parent_of("other-repo", 301) is None


def test_malformed_child_rows_are_dropped():
    rec = record(400, [child(401, [])])
    rec["children"] = [
        child(401, [400]),
        {"title": "no number"},
        {"number": "x", "title": "bad number"},
        "junk",
        None,
    ]
    path = tickets.repo_dir(REPO) / "splits" / "400.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec))
    got = split_record.read(REPO, 400)
    assert [c["number"] for c in got["children"]] == [401]
    assert split_record.parent_of(REPO, 401)["parent"] == 400


if __name__ == "__main__":
    failed = []
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS %s" % name)
            except Exception as exc:  # report every behaviour, not only the first that fails
                failed.append(name)
                print("FAIL %s: %r" % (name, exc))
    sys.exit(1 if failed else 0)
