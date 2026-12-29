#!/usr/bin/env python3
"""Strict closed-requirement rule (#1197): a closed requirement without merge evidence blocks a launch.

Pure functions only: next_to_launch and requirement_status. No git, no network."""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-strict-deps-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402

h = Harness("flow3 strict closed requirements")


def q(issue: int, requires: List[int]) -> Dict[str, Any]:
    return {"issue": issue, "title": "", "priority": "normal", "requires": list(requires), "related": [],
            "epic": None, "added": "2026-12-01T00:00:%02d+00:00" % (issue % 60), "state": "queued",
            "source": "tower"}


def launched(res: Dict[str, Any]) -> List[int]:
    return [tk["issue"] for tk in res["launch"]]


CLOSED = frozenset({1})

# ---- next_to_launch -------------------------------------------------------------------------------
res = tickets.next_to_launch([q(2, [1])], [], 3, closed=CLOSED)
blocked = res["blocked"]
h.test_result(
    "closed but not merged: not launched, blocked as closed-unmerged with a message",
    launched(res) == [] and len(blocked) == 1
    and {k: blocked[0].get(k) for k in ("issue", "blocker", "why")}
    == {"issue": 2, "blocker": 1, "why": "closed-unmerged"}
    and isinstance(blocked[0].get("message"), str) and blocked[0]["message"],
    repr(res))

res = tickets.next_to_launch([q(2, [1])], [], 3, closed=CLOSED, merged=frozenset({1}))
h.test_result("closed and merged: launches", launched(res) == [2] and not res["blocked"], repr(res))

res = tickets.next_to_launch([q(2, [1])], [], 3, closed=CLOSED, strict=False)
h.test_result("strict=False: closed alone launches", launched(res) == [2], repr(res))

res = tickets.next_to_launch([q(2, [1])], [], 3, closed=CLOSED, unverified={1: "lookup failed"})
h.test_result(
    "unverified requirement is blocked with why unverified",
    launched(res) == [] and [b.get("why") for b in res["blocked"]] == ["unverified"]
    and res["blocked"][0]["issue"] == 2 and res["blocked"][0]["blocker"] == 1,
    repr(res))

res = tickets.next_to_launch([q(2, [1])], [{"issue": 1, "status": "done", "stage": "done"}], 3, closed=CLOSED)
h.test_result("a backfill done flow launches with no merged entry", launched(res) == [2], repr(res))

# ---- requirement_status ---------------------------------------------------------------------------
st = tickets.requirement_status([1], [], {1: "closed"})
h.test_result(
    "requirement_status: closed without merge evidence is closed-unmerged, unmet",
    len(st) == 1 and st[0]["issue"] == 1 and st[0]["met"] is False and st[0]["why"] == "closed-unmerged"
    and "reopen" in st[0]["message"],
    repr(st))

st = tickets.requirement_status([1], [], {1: "closed"},
                                rows=[{"issue": 1, "state": "done", "status": "done", "source": "backfill"}])
h.test_result("requirement_status: a done registry row is merged and met",
              st[0]["met"] is True and st[0]["why"] == "merged", repr(st))

st = tickets.requirement_status([1], [], {1: "closed"}, strict=False)
h.test_result("requirement_status: strict=False gives closed and met",
              st[0]["met"] is True and st[0]["why"] == "closed", repr(st))

h.summarize_and_exit()
