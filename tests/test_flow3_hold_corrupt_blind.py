#!/usr/bin/env python3
"""Behaviour tests for hold fail-closed handling (scripts/flow3/hold.py): a corrupt hold file still holds."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
os.environ["FLOW3_HOME"] = temp_dir(prefix="flow3-hold-corrupt-")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import hold, tickets  # noqa: E402

h = Harness("flow3 hold corrupt")
REPO = "corruptrepo"
EPIC = 12


def check(name: str, got: Any, want: Any) -> None:
    h.test_result(name, got == want, "got %r, want %r" % (got, want))


tickets.add(REPO, EPIC, "Epic", requires=[1, 2], kind="epic")
d = hold.holds_dir(REPO)
d.mkdir(parents=True, exist_ok=True)
(d / "epic-12.json").write_text("not json")

got = hold.holds_for(REPO, 1)
check("corrupt hold file holds a member issue", bool(got), True)
check("reason names the unreadable file", "epic-12.json" in hold.reason_text(got), True)

h.summarize_and_exit()
