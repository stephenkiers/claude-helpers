#!/usr/bin/env python3
"""
Table test for plan_split.validate_split (#1144): every plan test_spec id must sit in exactly one ticket's `tests`,
no ticket may name an unknown test id, and ticket titles must be unique.
"""
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.plan_split import validate_split  # noqa: E402

h = Harness("flow3 plan split test assignment")


def unit(uid: str) -> Dict[str, Any]:
    return {"id": uid, "title": "Unit " + uid, "files": ["src/%s.py" % uid],
            "steps": ["do it"], "acceptance": ["AC1"], "after": []}


def spec(tid: str) -> Dict[str, str]:
    return {"id": tid, "behaviour": "behaviour " + tid, "test_file": "tests/test_%s.py" % tid, "home": "tests"}


PLAN = {"goal": "Make it work", "units": [unit("1"), unit("2")],
        "test_spec": [spec("T1"), spec("T2"), spec("T3")]}


def ticket(title: str, units: List[str], tests: List[str]) -> Dict[str, Any]:
    return {"title": title, "summary": "S", "units": units, "after": [], "tests": tests}


def split_of(a: List[str], b: List[str], title_b: str = "B") -> Dict[str, Any]:
    return {"tickets": [ticket("A", ["1"], a), ticket(title_b, ["2"], b)], "why": "two halves"}


# (name, split, whether it is accepted, text an error must mention)
CASES: List[Tuple[str, Dict[str, Any], bool, str]] = [
    ("each test id exactly once", split_of(["T1", "T2"], ["T3"]), True, ""),
    ("a test id in two tickets", split_of(["T1", "T2"], ["T2", "T3"]), False, "T2"),
    ("a plan test id in no ticket", split_of(["T1"], ["T3"]), False, "T2"),
    ("an unknown test id", split_of(["T1", "T2"], ["T3", "T9"]), False, "T9"),
    ("two tickets with the same title", split_of(["T1", "T2"], ["T3"], title_b="A"), False, "A"),
]
for name, split, ok, mention in CASES:
    errors = validate_split(PLAN, split, 0)
    if ok:
        h.test_result("validate_split: " + name, errors == [], "got %r" % errors)
    else:
        h.test_result("validate_split: rejects " + name, bool(errors) and any(mention in e for e in errors),
                      "got %r" % errors)

h.summarize_and_exit()
