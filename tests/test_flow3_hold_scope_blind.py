#!/usr/bin/env python3
"""Behaviour tests for hold scope (scripts/flow3/hold.py): holds_for resolves epic membership at call time."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
os.environ["FLOW3_HOME"] = temp_dir(prefix="flow3-hold-scope-")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import hold, tickets  # noqa: E402

h = Harness("flow3 hold scope")
EPIC = 100


def check(name: str, got: Any, want: Any) -> None:
    h.test_result(name, got == want, "got %r, want %r" % (got, want))


def held_by(repo: str, issue: int) -> list:
    return sorted((x.scope, x.target) for x in hold.holds_for(repo, issue))


# epic hold follows the registry as it is when asked
tickets.add("er", EPIC, "Epic", requires=[1, 2], kind="epic")
hold.place("er", "epic", EPIC)
check("member is covered", held_by("er", 1), [("epic", EPIC)])
check("non-member is not covered", held_by("er", 3), [])

tickets.remove("er", EPIC)
tickets.add("er", EPIC, "Epic", requires=[1, 2, 3], kind="epic")
check("issue added to the epic is covered", held_by("er", 3), [("epic", EPIC)])

tickets.remove("er", EPIC)
tickets.add("er", EPIC, "Epic", requires=[2, 3], kind="epic")
check("issue removed from the epic is not covered", held_by("er", 1), [])
check("remaining member still covered", held_by("er", 2), [("epic", EPIC)])

# ticket hold covers only its target
hold.place("tr", "ticket", 5)
check("ticket hold covers its target", held_by("tr", 5), [("ticket", 5)])
check("ticket hold covers no other issue", held_by("tr", 6), [])

# repo hold covers any issue
hold.place("rr", "repo", None)
check("repo hold covers any issue", [held_by("rr", n) for n in (1, 42, 9999)],
      [[("repo", None)]] * 3)

h.summarize_and_exit()
