#!/usr/bin/env python3
"""
Tests for scripts/flow3/mustdo.py: splitting a send-back note into points, recording send-backs, closing items,
and the merge gate's one line per item. A dict-backed stand-in for the flow folder; no git, no model.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import mustdo  # noqa: E402

h = Harness("flow3 must-do list tests")


class Flow:
    def __init__(self) -> None:
        self.docs: Dict[str, Any] = {}

    def data(self, key: str) -> Dict[str, Any]:
        return dict(self.docs.get(key) or {})

    def set_data(self, key: str, doc: Dict[str, Any]) -> None:
        self.docs[key] = doc


# -- splitting ---------------------------------------------------------------------------------
h.test_result("bullet lines are one point each, and an unmarked line continues the bullet above it",
              mustdo.split_sendback("- Rename the helper\n  in src/a.py\n* Add a docstring\n1. Drop the flag")
              == ["Rename the helper in src/a.py", "Add a docstring", "Drop the flag"])
h.test_result("plain lines are one point each",
              mustdo.split_sendback("Rename the helper\n\nAdd a docstring") == ["Rename the helper", "Add a docstring"])
h.test_result("a single line is split into sentences",
              mustdo.split_sendback("Rename the helper. Add a docstring to b.py!") ==
              ["Rename the helper.", "Add a docstring to b.py!"])
h.test_result("a sentence end before a lower-case word is not a split",
              mustdo.split_sendback("Use e.g. the helper.") == ["Use e.g. the helper."])
h.test_result("empty notes give no points", mustdo.split_sendback("  \n ") == [])

# -- recording a send-back ---------------------------------------------------------------------
f = Flow()
ids = mustdo.record_sendback(f, "- one\n- two")
h.test_result("a multi-point send-back becomes one open item per point, numbered by batch",
              ids == ["sb1-1", "sb1-2"] and [(i["source"], i["status"]) for i in mustdo.items(f)]
              == [("sendback", "open")] * 2 and f.data("sendback")["items"] == ids
              and f.data("sendback")["handled"] is False, str(f.docs))
mustdo.mark_fixed(f, ["sb1-1"])
h.test_result("the send-back stays unhandled while one of its points is open", f.data("sendback")["handled"] is False)
more = mustdo.record_sendback(f, "three")
h.test_result("a second send-back before the first is handled is a new batch, kept with the open first one",
              more == ["sb2-1"] and f.data("sendback")["items"] == ["sb1-1", "sb1-2", "sb2-1"], str(f.data("sendback")))
mustdo.mark_fixed(f, ["sb1-2"])
mustdo.dispose(f, ["sb2-1"], "left", "not worth it")
h.test_result("the send-back is handled once every point is fixed or dispositioned",
              f.data("sendback")["handled"] is True and mustdo.open_items(f) == [], str(f.docs))

f = Flow()
f.set_data("sendback", {"notes": "First. Second.", "handled": False})
h.test_result("an older unhandled send-back with no items is split when read",
              mustdo.ensure_sendback(f) == ["sb1-1", "sb1-2"] and f.data("sendback")["items"] == ["sb1-1", "sb1-2"])

# -- dispositions ------------------------------------------------------------------------------
f = Flow()
mustdo.add(f, [{"id": "r0-1", "source": "answer", "text": "Close the file"}])
mustdo.dispose(f, ["r0-1"], "followup", "tracked", 41)
row = mustdo.items(f)[0]
h.test_result("a follow-up disposition keeps its issue and reason",
              (row["status"], row["disposition"], row["issue"], row["reason"]) == ("dispositioned", "followup", 41, "tracked"),
              str(row))
mustdo.mark_fixed(f, ["r0-1"])
h.test_result("a dispositioned item is not marked fixed afterwards", mustdo.items(f)[0]["status"] == "dispositioned")

# -- merge gate lines --------------------------------------------------------------------------
f = Flow()
mustdo.add(f, [{"id": "r0-1", "source": "answer", "text": "Close the file"},
               {"id": "sb1-1", "source": "sendback", "text": "Rename the helper"},
               {"id": "r1-2", "source": "cap", "text": "Guard the input"}])
mustdo.mark_fixed(f, ["r0-1"])
mustdo.dispose(f, ["r1-2"], "left", "internal only")
got = mustdo.lines(f)
h.test_result("one line per item, open first, each with its state, text, source and id", got == [
    "  - OPEN: Rename the helper [your send-back note, sb1-1]",
    "  - left as-is (internal only): Guard the input [a serious finding left when the review rounds ran out, r1-2]",
    "  - FIXED: Close the file [you asked for this fix, r0-1]"], "\n".join(got))

if __name__ == "__main__":
    h.summarize_and_exit()
