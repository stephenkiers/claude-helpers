#!/usr/bin/env python3
"""
Tests for plan_split.ticket_bodies (#1144 T2): each ticket's own test specs, the 'Out of scope here' list of
siblings, its units' steps and acceptance, the plan non-goals and the already-decided section.
"""
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.plan_split import DECIDED_HEADING, ticket_bodies  # noqa: E402

h = Harness("flow3 plan split bodies")


def unit(uid: str, title: str, step: str, acc: str) -> Dict[str, Any]:
    return {"id": uid, "title": title, "files": ["src/%s.py" % uid], "steps": [step], "acceptance": [acc], "after": []}


def spec(tid: str, behaviour: str) -> Dict[str, str]:
    return {"id": tid, "behaviour": behaviour, "test_file": "tests/test_%s.py" % tid, "home": "tests"}


PLAN = {"goal": "Make it work", "non_goals": ["Rewrite the world"],
        "units": [unit("1", "Alpha unit", "wire alpha step", "alpha accepted"),
                  unit("2", "Beta unit", "wire beta step", "beta accepted")],
        "test_spec": [spec("T1", "alpha behaves wonderfully"), spec("T2", "beta behaves splendidly")]}
SPLIT = {"tickets": [{"title": "Ticket One", "summary": "S1", "units": ["1"], "after": [], "tests": ["T1"]},
                     {"title": "Ticket Two", "summary": "S2", "units": ["2"], "after": [0], "tests": ["T2"]}],
         "why": "halves"}
RULING = {"parent": 1, "question_id": "q1", "stage": "plan", "kind": "behaviour", "question": "Use the cache?",
          "options": [{"id": "yes", "label": "Yes, cache it"}, {"id": "no", "label": "No cache"}],
          "option_id": "yes", "answer_text": "", "reason": "", "source": "human"}


def section(body: str, heading: str) -> str:
    """Text under a '## <heading>' line (heading matched by prefix, case-insensitive) up to the next '## '."""
    parts = re.split(r"(?m)^## ", body)
    for p in parts[1:]:
        if p.split("\n", 1)[0].strip().lower().startswith(heading.lower()):
            return p.split("\n", 1)[1] if "\n" in p else ""
    return ""


bodies = ticket_bodies(1144, PLAN, SPLIT, [RULING], [])
one, two = bodies[0]["body"], bodies[1]["body"]
tests_one, tests_two = section(one, "Tests"), section(two, "Tests")
out_one, out_two = section(one, "Out of scope here"), section(two, "Out of scope here")
decided = section(one, DECIDED_HEADING.lstrip("# ").strip())

CHECKS = [
    ("own test spec is under Tests", "alpha behaves wonderfully" in tests_one and "beta behaves splendidly" in tests_two),
    ("sibling test spec is not in the body",
     "beta behaves splendidly" not in one and "alpha behaves wonderfully" not in two),
    ("out of scope names the sibling ticket and its unit titles",
     "Ticket Two" in out_one and "Beta unit" in out_one and "Ticket One" in out_two and "Alpha unit" in out_two),
    ("out of scope omits the ticket's own title and units",
     "Ticket One" not in out_one and "Alpha unit" not in out_one
     and "Ticket Two" not in out_two and "Beta unit" not in out_two),
    ("own steps and acceptance appear, siblings' do not",
     "wire alpha step" in one and "alpha accepted" in one and "wire beta step" not in one
     and "wire beta step" in two and "beta accepted" in two),
    ("plan non-goals appear", "Rewrite the world" in one and "Rewrite the world" in two),
    ("decided section lists the question and chosen option label",
     DECIDED_HEADING in one and "Use the cache?" in decided and "Yes, cache it" in decided
     and "No cache" not in decided),
    ("result carries tests ids", bodies[0].get("tests") == ["T1"] and bodies[1].get("tests") == ["T2"]),
]
for name, ok in CHECKS:
    h.test_result("ticket_bodies: " + name, ok, "\n" + one + "\n----\n" + two)

h.summarize_and_exit()
