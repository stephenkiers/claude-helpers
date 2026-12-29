#!/usr/bin/env python3
"""#1510: a check stop's card says what was really tried, and names the failing tests apart from the wording."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import stop_copy  # noqa: E402

h = Harness("flow3 check stop wording (#1510)")
FIELDS = ("headline", "what_happened", "recommended", "choices")

FIX = "Fix it by hand and commit, then resume"
PUT_AWAY = "Put it away if the work is no longer wanted"
RECOMMENDED = ("Open Details to see what fails, fix it in the worktree and commit, then resume. A resume runs the "
               "check again, so a real failure stops it here again until it is fixed.")


def wording(headline, what_happened, second_choice):
    return {"headline": headline, "what_happened": what_happened, "recommended": RECOMMENDED,
            "choices": [FIX, second_choice, PUT_AWAY]}


def not_fixed(what_happened):
    return wording("A check failed", what_happened, "Resume to run the check again")


NEUTRAL = not_fixed("A check failed, so this ticket stopped.")
NONE = not_fixed("A check failed and no automatic fix was tried for this failure.")
NO_FIXER = not_fixed("A check failed and no fixer could be started for this failure.")
ONE_ROUND = wording("The check still fails", "The check still fails after 1 automatic fix round.",
                    "Resume to let the fixers try again")
TWO_ROUNDS = wording("The check still fails", "The check still fails after 2 automatic fix rounds.",
                     "Resume to let the fixers try again")
JUDGE = wording("The check still fails", "The automatic fixes that were tried did not clear the failure.",
                "Resume to try again")


def check_stop(**extra):
    stop = {"cls": "check", "reason": "the check failed", "stage": "fix"}
    stop.update(extra)
    return stop


# --- T4: a merge-stage check stop where nothing was tried -------------------------------------------------
merge = stop_copy.describe_stop(check_stop(stage="merge", tried=[]))
h.test_result("a merge check stop with nothing tried says no automatic fix was tried", merge == NONE, repr(merge))
h.test_result("it does not say attempts ran out", "ran out" not in json.dumps(merge), repr(merge))
h.test_result("it offers no fixer choice", not any("fixer" in c for c in merge["choices"]), repr(merge))
other_stage = stop_copy.describe_stop(check_stop(stage="ship", tried=[]))
h.test_result("the same facts at another stage give the same text", other_stage == merge, repr(other_stage))

# --- T5: the exact wording for each kind of tried ---------------------------------------------------------
VARIANTS = (
    ("one round", {"tried": ["fixer round 1"]}, ONE_ROUND),
    ("two rounds", {"tried": ["fixer round 1", "fixer round 2"]}, TWO_ROUNDS),
    ("judge", {"tried": ["2 judge rounds"]}, JUDGE),
    ("no fixer", {"tried": ["the fast check, with no fixer"]}, NO_FIXER),
    ("nothing tried", {"tried": []}, NONE),
    ("missing tried", {}, NEUTRAL),
    ("null tried", {"tried": None}, NEUTRAL),
    ("a string as tried", {"tried": "fixer round 1"}, NEUTRAL),
    ("a number as tried", {"tried": 3}, NEUTRAL),
    ("a non-string entry", {"tried": [3]}, NEUTRAL),
    ("an unrecognised entry", {"tried": ["something else"]}, NEUTRAL),
)
for name, extra, want in VARIANTS:
    try:
        got = stop_copy.describe_stop(check_stop(**extra))
    except Exception as exc:  # the wording must never raise
        got = repr(exc)
    h.test_result("check wording: %s" % name, got == want, repr(got))
h.test_result("describe gives the neutral check text", stop_copy.describe("check") == NEUTRAL,
              repr(stop_copy.describe("check")))

# --- T6: every other class is left as describe has it -----------------------------------------------------
REASON = "issue #4 depends on #9, which is not merged yet"
for cls in tuple(c for c in stop_copy.CLASSES if c != "check") + ("no-such-class",):
    got = stop_copy.describe_stop({"cls": cls, "reason": REASON, "tried": ["fixer round 1"],
                                   "failing_tests": ["tests/test_a.py::test_one"]})
    h.test_result("%s: describe_stop equals describe, with no failing key" % cls,
                  got == stop_copy.describe(cls, REASON) and "failing" not in got, repr(got))


# --- T7: the failing test names ---------------------------------------------------------------------------
def names(count):
    return ["test_%d" % i for i in range(count)]


def view(shown, more=0, at_least=False):
    return {"names": shown, "more": more, "at_least": at_least}


ID = "tests/test_a.py::test_one"
VIEWS = (
    ("a few names", names(3), view(names(3))),
    ("five shown, the rest counted", names(7), view(names(5), 2)),
    ("nine entries are an exact count", names(9), view(names(5), 4)),
    ("ten entries are a lower bound", names(10), view(names(5), 5, True)),
    ("only ten entries are read", names(12), view(names(5), 5, True)),
    ("an eleventh name is not seen", ["a"] * 10 + ["b"], view(["a"])),
    ("ten entries, all shown", ["a", "b"] * 5, view(["a", "b"])),
    ("ten entries, one not shown", names(6) + ["test_0"] * 4, view(names(5), 1, True)),
    ("control characters become one space", ["a\x00\x1bb\n\tc  d"], view(["a b c d"])),
    ("bidirectional characters are removed", ["\u202eab\u2066cd\u2069\u200f"], view(["abcd"])),
    ("a name of 100 characters is kept", ["x" * 100], view(["x" * 100])),
    ("a longer name is cut to 100", ["x" * 101], view(["x" * 99 + "\u2026"])),
    ("a pytest message and repeats are dropped",
     [ID + " - AssertionError: boom", ID, ID + " - other"], view([ID])),
    ("a dash in a name without :: stays", ["renders a - b"], view(["renders a - b"])),
    ("a parametrised id with a dash stays whole",
     ["tests/test_a.py::test_sub[5 - 3]"], view(["tests/test_a.py::test_sub[5 - 3]"])),
    ("parametrised ids with a dash stay distinct",
     ["tests/test_a.py::test_sub[5 - 3]", "tests/test_a.py::test_sub[5 - 4]"],
     view(["tests/test_a.py::test_sub[5 - 3]", "tests/test_a.py::test_sub[5 - 4]"])),
    ("a message after a parametrised id is dropped",
     ["tests/test_a.py::test_sub[5 - 3] - assert 1 == 2"], view(["tests/test_a.py::test_sub[5 - 3]"])),
    ("a dash inside brackets before a message",
     ["tests/test_a.py::test_x[a - b] - assert 1 == 2", "tests/test_a.py::test_x[a - c]"],
     view(["tests/test_a.py::test_x[a - b]", "tests/test_a.py::test_x[a - c]"])),
    ("an unbalanced bracket does not keep a message",
     ["tests/t.py::test_p[[] - boom"], view(["tests/t.py::test_p[[]"])),
    ("empty names are dropped", ["", "  ", "\u202e", "a"], view(["a"])),
    ("no entries", [], None),
    ("no usable names", ["", " \n ", "\u202e"], None),
    ("None", None, None),
    ("a string", "test_one", None),
    ("a number", 3, None),
    ("a dict", {"test_one": 1}, None),
)
for name, value, want in VIEWS:
    got = stop_copy.failing_view(value)
    h.test_result("failing_view: %s" % name, got == want, repr(got))

FAILING = ["tests/test_zebra.py::test_stripes_%d" % i for i in range(7)]
for label, tried in (("nothing tried", []), ("one round", ["fixer round 1"]), ("judge", ["2 judge rounds"]),
                     ("unknown", None)):
    got = stop_copy.describe_stop(check_stop(tried=tried, failing_tests=FAILING))
    text = json.dumps({k: got[k] for k in FIELDS})
    h.test_result("%s: the names are under failing and not in the wording" % label,
                  got.get("failing") == view(FAILING[:5], 2) and "zebra" not in text and "stripes" not in text,
                  repr(got))
h.test_result("a check stop with no usable names has no failing key",
              "failing" not in stop_copy.describe_stop(check_stop(tried=[], failing_tests=[""])))

h.summarize_and_exit()
