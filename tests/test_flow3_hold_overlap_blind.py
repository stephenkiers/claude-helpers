#!/usr/bin/env python3
"""Behaviour tests for overlapping holds (scripts/flow3/hold.py): lifting one leaves the other."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
os.environ["FLOW3_HOME"] = temp_dir(prefix="flow3-hold-overlap-")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import hold, tickets  # noqa: E402

h = Harness("flow3 hold overlap")
REPO = "overlaprepo"
EPIC = 100
ISSUE = 5


def check(name: str, got: Any, want: Any) -> None:
    h.test_result(name, got == want, "got %r, want %r" % (got, want))


def held_by(issue: int) -> list:
    return sorted((x.scope, x.target) for x in hold.holds_for(REPO, issue))


tickets.add(REPO, EPIC, "Epic", requires=[ISSUE, 6], kind="epic")
hold.place(REPO, "ticket", ISSUE)
hold.place(REPO, "epic", EPIC)
check("both holds cover the issue", held_by(ISSUE), [("epic", EPIC), ("ticket", ISSUE)])

lifted = hold.lift(REPO, "epic", EPIC)
check("epic hold was lifted", lifted.scope if lifted else None, "epic")
check("only the ticket hold remains", held_by(ISSUE), [("ticket", ISSUE)])
check("other epic member is no longer held", held_by(6), [])

h.summarize_and_exit()
