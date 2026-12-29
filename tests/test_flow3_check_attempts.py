#!/usr/bin/env python3
"""#1510: ``check_attempts.classify`` reads a check stop's ``tried`` list to say what was tried automatically."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import check_attempts as ca  # noqa: E402

h = Harness("flow3 check attempts (#1510)")

REFUSED = ca.REFUSAL_PREFIX + ": nothing changed in the worktree since this stop"
OTHER = "something nobody has heard of"
NOT_FIXING = [ca.RERAN_FAILED, ca.RERAN_AFTER_TIMEOUT, ca.RERAN_AFTER_INSTALL, ca.MERGED_BASE,
              ca.USED_RECORDED_RED, ca.ran_exit("make install", 1), ca.RAN_ON_MERGE_TREE]
ONE, TWO = ca.fixer_round(1), ca.fixer_round(2)


def check(name, tried, kind, rounds=0):
    got = ca.classify(tried)
    h.test_result(name, (got.kind, got.rounds) == (kind, rounds), "%r -> %r" % (tried, got))


def check_list(name, tried, kind, rounds=0):
    """A list case, checked as given and with a refused resume before and after it, which changes nothing."""
    check(name, tried, kind, rounds)
    check(name + ", with refused resumes", [REFUSED] + tried + [REFUSED], kind, rounds)


# --- nothing was tried to fix it --------------------------------------------------------------------------
check_list("an empty list is none", [], "none")
for entry in NOT_FIXING:
    check_list("%s alone is none" % entry, [entry], "none")
check_list("all the entries that fix nothing together are none", NOT_FIXING, "none")

# --- fixer rounds -----------------------------------------------------------------------------------------
check_list("one fixer round", [ONE], "rounds", 1)
check_list("two fixer rounds", [ONE, TWO], "rounds", 2)
for extra in NOT_FIXING + [OTHER]:
    check_list("one round beside %s" % extra, [extra, ONE], "rounds", 1)
    check_list("two rounds beside %s" % extra, [ONE, extra, TWO], "rounds", 2)
check_list("the spec tests list counts one round",
           [ca.ran_red("pytest tests/test_a.py"), ca.ONE_FIXER_ROUND, ca.SPEC_TESTS_AGAIN_RED], "rounds", 1)

# --- no fixer, judge --------------------------------------------------------------------------------------
for entry in (ca.SPEC_TESTS_NO_FIXER, ca.FAST_CHECK_NO_FIXER):
    check_list("%s is no_fixer" % entry, [entry], "no_fixer")
for entry in (ca.judge_rounds(2), ca.JUDGE_FIXES, ca.JUDGE_TEST_EDIT):
    check_list("%s is judge" % entry, [entry], "judge")

# --- unknown ----------------------------------------------------------------------------------------------
for value in (None, ONE, 3):
    check("%r, not a list, is unknown" % (value,), value, "unknown")
check_list("a non-string entry is unknown", [3], "unknown")
check_list("a non-string entry beside a fixer round is unknown", [ONE, None], "unknown")
check_list("an unrecognised entry is unknown", [OTHER], "unknown")
check_list("an unrecognised entry beside a re-run is unknown", [ca.RERAN_FAILED, OTHER], "unknown")
check_list("entries are matched whole", [ca.RERAN_FAILED + " and more"], "unknown")

h.summarize_and_exit()
