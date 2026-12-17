#!/usr/bin/env python3
"""Spec test for the record of typed answers (#1232)."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = Path(temp_dir(prefix="flow3-test-"))
os.environ["FLOW3_HOME"] = str(_TMP / "home")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

h = Harness("flow3 record of typed answers")
flow = FlowDir.create("proj", 1, "Typed", _TMP / "proj")


def row_for(qid, text, entry):
    # The two rows differ in every identifying field, however the key is built from them.
    return {"key": "plan:%s" % qid, "stage": "plan", "question_id": qid, "text": text, "entry": entry,
            "reading": {"option_id": "", "instruction": "reading of " + qid, "clear": True}}


def values(node):
    if isinstance(node, dict):
        node = list(node.values())
    if isinstance(node, list):
        return [v for item in node for v in values(item)]
    return [node]


def rows_with(value):
    """The stored rows (event logs aside) holding `value` exactly, as any field."""
    found = []
    for path in sorted(_TMP.glob("home/**/*.jsonl")):
        if path.name == "events.jsonl":
            continue
        for line in path.read_text(encoding="utf-8").split("\n"):
            if line.strip() and value in values(json.loads(line)):
                found.append(json.loads(line))
    return found


first_text = "  Use the zebra queue — café.\n\nBut keep the   retries."
second_text = "Rename it to yak fetcher"
first = row_for("q1", first_text, "marked")

key1 = record.note_free_text(flow, dict(first))
again = record.note_free_text(flow, dict(first))
key2 = record.note_free_text(flow, row_for("q2", second_text, "split"))
h.test_result("T7: the same answer keeps its key, another answer gets its own",
              bool(key1) and again == key1 and key2 != key1, repr((key1, again, key2)))
h.test_result("T7: one row per key, with the words verbatim",
              len(rows_with(first_text)) == 1 and len(rows_with(second_text)) == 1,
              repr((rows_with(first_text), rows_with(second_text))))

record.note_free_text_outcome(flow, key1, "outcome-followup")
# The outcome may sit on the answer's row or on a later line under the same key.
about_first = values(rows_with(key1))
h.test_result("T7: the key holds the words, entry kind, reading and outcome",
              all(v in about_first for v in (first_text, "marked", "reading of q1", "outcome-followup")),
              repr(about_first))
h.test_result("T7: the outcome goes to its own key only, without copying the words",
              second_text not in about_first and "outcome-followup" not in values(rows_with(key2))
              and len(rows_with(first_text)) == 1, repr((about_first, rows_with(key2))))

h.summarize_and_exit()
