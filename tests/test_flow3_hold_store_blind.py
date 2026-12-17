#!/usr/bin/env python3
"""Behaviour tests for the flow3 hold store (scripts/flow3/hold.py): place, re-place, lift."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
os.environ["FLOW3_HOME"] = temp_dir(prefix="flow3-hold-test-")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import hold  # noqa: E402
from scripts.flow3.types import STOP_CLASSES  # noqa: E402

h = Harness("flow3 hold store")
REPO = "holdrepo"


def check(name: str, got: Any, want: Any) -> None:
    h.test_result(name, got == want, "got %r, want %r" % (got, want))


def files() -> list:
    d = hold.holds_dir(REPO)
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


check("held is a stop class", "held" in STOP_CLASSES, True)

# one file per scope and target
t, created_t = hold.place(REPO, "ticket", 7, reason="pause")
e, created_e = hold.place(REPO, "epic", 3)
r, created_r = hold.place(REPO, "repo", None)
check("new holds are created", (created_t, created_e, created_r), (True, True, True))
check("one file per scope and target", files(), ["epic-3.json", "repo.json", "ticket-7.json"])
check("hold carries its fields", (t.repo, t.scope, t.target, t.reason), (REPO, "ticket", 7, "pause"))

# placing the same scope again returns the existing hold
again, created_again = hold.place(REPO, "ticket", 7, reason="other")
check("re-place is not created", created_again, False)
check("re-place returns the existing hold", again.id, t.id)
check("re-place adds no file", len(files()), 3)

# lift removes and returns it
lifted = hold.lift(REPO, "ticket", 7)
check("lift returns the hold", lifted.id if lifted else None, t.id)
check("lift removes the file", files(), ["epic-3.json", "repo.json"])
check("lift of an absent hold is None", hold.lift(REPO, "ticket", 7), None)
check("lift of a never-placed epic is None", hold.lift(REPO, "epic", 99), None)

lifted_repo = hold.lift(REPO, "repo", None)
check("lift repo hold", lifted_repo.id if lifted_repo else None, r.id)
check("remaining file", files(), ["epic-3.json"])

h.summarize_and_exit()
