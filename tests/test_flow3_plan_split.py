#!/usr/bin/env python3
"""
Table tests for scripts/flow3/plan_split.py (#944 part 1): the plan size test, the mechanical check of a proposed
split into linked tickets, the card that asks split or continue, and the text of each proposed ticket.
"""
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import schemas  # noqa: E402
from scripts.flow3.plan_split import oversize, split_question, ticket_bodies, validate_split  # noqa: E402

h = Harness("flow3 plan split")


def unit(uid: str, after: Tuple[str, ...] = (), title: str = "", files: Tuple[str, ...] = ()) -> Dict[str, Any]:
    return {"id": uid, "title": title or "Unit " + uid, "files": list(files) or ["src/%s.py" % uid],
            "steps": ["do it"], "acceptance": ["AC1"], "after": list(after)}


def plan_of(*units: Dict[str, Any]) -> Dict[str, Any]:
    return {"goal": "Make it work", "units": list(units)}


def ticket(title: str, units: List[str], after: Tuple[Any, ...] = (), summary: str = "S",
           tests: Tuple[str, ...] = ()) -> Dict[str, Any]:
    return {"title": title, "summary": summary, "units": units, "after": list(after), "tests": list(tests)}


# -- oversize -------------------------------------------------------------------------------------

SIX = plan_of(*(unit(str(i)) for i in range(1, 7)))
OVERSIZE: List[Tuple[str, Dict[str, Any], int, bool]] = [
    ("at the limit is not oversize", plan_of(*(unit(str(i)) for i in range(1, 6))), 5, False),
    ("one over the limit is oversize", SIX, 5, True),
    ("under the limit is not oversize", plan_of(unit("1"), unit("2")), 5, False),
    ("limit 0 is off", SIX, 0, False),
    ("a negative limit is off", SIX, -1, False),
    ("non-dict units are not counted", {"units": [unit("1"), "x", 3, None, unit("2")]}, 1, True),
    ("only non-dict units count as none", {"units": ["a", "b", "c"]}, 1, False),
    ("units not a list count as none", {"units": "abcdef"}, 1, False),
    ("no units key counts as none", {}, 1, False),
]
for name, plan, limit, want in OVERSIZE:
    h.test_result("oversize: " + name, oversize(plan, limit) is want)

# -- validate_split -------------------------------------------------------------------------------

# Units 1..4; 2 depends on 1, 4 depends on 3, 3 depends on 2.
CHAIN = plan_of(unit("1"), unit("2", ("1",)), unit("3", ("2",)), unit("4", ("3",)))
GOOD = {"tickets": [ticket("A", ["1", "2"]), ticket("B", ["3", "4"], [0])], "why": "two halves"}
THREE = {"tickets": [ticket("A", ["1"]), ticket("B", ["2"], [0]), ticket("C", ["3", "4"], [1])], "why": ""}

# (name, plan, split, limit, expected errors)
VALIDATE: List[Tuple[str, Dict[str, Any], Dict[str, Any], int, List[str]]] = [
    ("an acceptable split", CHAIN, GOOD, 2, []),
    ("a dependency reached through another ticket is acceptable", CHAIN, THREE, 2, []),
    ("limit 0 does not cap ticket size", CHAIN, GOOD, 0, []),
    ("fewer than two tickets", CHAIN, {"tickets": [ticket("A", ["1", "2", "3", "4"])]}, 0,
     ["a split needs at least two tickets, and this one has 1"]),
    ("tickets missing", CHAIN, {"why": "x"}, 0,
     ["a split needs at least two tickets, and this one has 0",
      "unit 1 is not in any ticket", "unit 2 is not in any ticket",
      "unit 3 is not in any ticket", "unit 4 is not in any ticket"]),
    ("a ticket with no title", CHAIN, {"tickets": [ticket("  ", ["1", "2"]), ticket("B", ["3", "4"], [0])]}, 2,
     ["ticket 1 has no title"]),
    ("a ticket with no units", CHAIN,
     {"tickets": [ticket("A", ["1", "2"]), ticket("B", ["3", "4"], [0]), ticket("C", [], [1])]}, 2,
     ["ticket 3 has no units"]),
    ("a unit left out", CHAIN, {"tickets": [ticket("A", ["1", "2"]), ticket("B", ["3"], [0])]}, 2,
     ["unit 4 is not in any ticket"]),
    ("a unit in two tickets", CHAIN, {"tickets": [ticket("A", ["1", "2"]), ticket("B", ["2", "3", "4"], [0])]}, 0,
     ["unit 2 is in more than one ticket (1 and 2)"]),
    ("an unknown unit", CHAIN, {"tickets": [ticket("A", ["1", "2", "9"]), ticket("B", ["3", "4"], [0])]}, 0,
     ["ticket 1 names unit 9, which is not in the plan"]),
    ("a ticket over the limit", CHAIN, {"tickets": [ticket("A", ["1"]), ticket("B", ["2", "3", "4"], [0])]}, 2,
     ["ticket 2 has 3 units, more than the limit of 2"]),
    ("after names a later ticket", CHAIN, {"tickets": [ticket("A", ["1", "2"], [1]), ticket("B", ["3", "4"], [0])]}, 2,
     ["ticket 1 comes after 1, which is not an earlier ticket in the list"]),
    ("after names itself", CHAIN, {"tickets": [ticket("A", ["1", "2"]), ticket("B", ["3", "4"], [0, 1])]}, 2,
     ["ticket 2 comes after 1, which is not an earlier ticket in the list"]),
    ("after names a negative index", CHAIN, {"tickets": [ticket("A", ["1", "2"]), ticket("B", ["3", "4"], [-1, 0])]}, 2,
     ["ticket 2 comes after -1, which is not an earlier ticket in the list"]),
    ("after holds a non-integer", CHAIN, {"tickets": [ticket("A", ["1", "2"]), ticket("B", ["3", "4"], ["0", True])]}, 2,
     ["ticket 2 comes after '0', which is not an earlier ticket in the list",
      "ticket 2 comes after True, which is not an earlier ticket in the list",
      "unit 3 (ticket 2) depends on unit 2 (ticket 1), but ticket 2 does not come after ticket 1"]),
    ("a dependency in a ticket not listed in after", CHAIN,
     {"tickets": [ticket("A", ["1", "2"]), ticket("B", ["3", "4"])]}, 2,
     ["unit 3 (ticket 2) depends on unit 2 (ticket 1), but ticket 2 does not come after ticket 1"]),
    ("a dependency in a later ticket", plan_of(unit("1", ("2",)), unit("2")),
     {"tickets": [ticket("A", ["1"]), ticket("B", ["2"], [0])]}, 1,
     ["unit 1 (ticket 1) depends on unit 2 (ticket 2), but ticket 1 does not come after ticket 2"]),
]
for name, plan, split, limit, want in VALIDATE:
    got = validate_split(plan, split, limit)
    h.test_result("validate_split: " + name, got == want, "\n got: %r\nwant: %r" % (got, want))

# -- schema ---------------------------------------------------------------------------------------

SCHEMA: List[Tuple[str, Any, bool]] = [
    ("an acceptable split matches PLAN_SPLIT", GOOD, True),
    ("one ticket fails PLAN_SPLIT", {"tickets": [ticket("A", ["1"])], "why": "x"}, False),
    ("a string in after fails PLAN_SPLIT", {"tickets": [ticket("A", ["1"]), ticket("B", ["2"], ["0"])], "why": ""}, False),
    ("a ticket with no units fails PLAN_SPLIT", {"tickets": [ticket("A", []), ticket("B", ["2"])], "why": ""}, False),
    ("a missing why fails PLAN_SPLIT", {"tickets": [ticket("A", ["1"]), ticket("B", ["2"])]}, False),
]
for name, instance, ok in SCHEMA:
    errs = schemas.validate(instance, schemas.PLAN_SPLIT)
    h.test_result("schema: " + name, (errs == []) is ok, repr(errs))

# -- split_question -------------------------------------------------------------------------------

CARD_PLAN = plan_of(*(unit(str(i), title="Part %d" % i) for i in range(1, 8)))
CARD_SPLIT = {"tickets": [ticket("Core", ["1", "2", "3"]), ticket("Edges", ["4", "5"], [0]),
                          ticket("Docs", ["6", "7"], [0, 1])], "why": "The core stands alone."}
card = split_question(CARD_PLAN, CARD_SPLIT, 5)
options = {o["id"]: o for o in card["options"]}
CARD: List[Tuple[str, bool]] = [
    ("id is plan-split", card["id"] == "plan-split"),
    ("question counts units, limit and tickets",
     card["question"] == "This plan has 7 units, more than the 5 this repo allows in one ticket. "
                         "Split it into 3 linked tickets, or continue as one?"),
    ("context lists each ticket, its units and order, then why",
     card["context"].split("\n") == ["1. Core: Part 1, Part 2, Part 3", "2. Edges: Part 4, Part 5; after 1",
                                     "3. Docs: Part 6, Part 7; after 1, 2", "The core stands alone."]),
    ("two options, split and continue", [o["id"] for o in card["options"]] == ["split", "continue"]),
    ("split label counts the tickets", options["split"]["label"] == "Split into 3 tickets"),
    ("split says the flow stops", "this flow stops" in options["split"]["consequence"]),
    ("continue label", options["continue"]["label"] == "Continue as one ticket"),
    ("continue names the cost", "more review rounds" in options["continue"]["consequence"]),
    ("every option has id, label and consequence",
     all(set(o) == {"id", "label", "consequence"} and all(o.values()) for o in card["options"])),
    ("recommended is split", card["recommended"] == "split"),
    ("kind is behaviour", card["kind"] == "behaviour"),
    ("must ask", card["must_ask"] is True),
    ("not reversible", card["reversible"] is False),
    ("themes", card["themes"] == ["plan-split"]),
    ("outcome is the split's outcome", card["outcome"] == options["split"]["consequence"]),
    ("expert view favours split",
     len(card["expert_views"]) == 1 and card["expert_views"][0]["favours"] == "split"
     and all(card["expert_views"][0].get(k) for k in ("expert", "favours", "why"))),
    ("card validates against the QUESTION schema", schemas.validate(card, schemas.QUESTION) == []),
]
for name, ok in CARD:
    h.test_result("split_question: " + name, ok, repr(card))
no_why = split_question(CARD_PLAN, {"tickets": CARD_SPLIT["tickets"], "why": " "}, 5)
h.test_result("split_question: a blank why adds no line", len(no_why["context"].split("\n")) == 3, no_why["context"])

# -- ticket_bodies --------------------------------------------------------------------------------

MD_PLAN = {"goal": "Ship *fast* `now`", "non_goals": ["Rewrite `it`"],
           "acceptance_criteria": [{"id": "AC1", "text": "It ships"}],
           "units": [
               unit("a", title="Add `foo` [x] *bold*", files=("src/_under_score_.py", "docs/#hash.md")),
               unit("b", title="Plain", files=("b.py",)),
           ],
           "interfaces": [{"name": "foo", "signature": "foo() -> None", "file": "src/_under_score_.py"},
                          {"name": "plain", "signature": "plain() -> int", "file": "b.py"}],
           "test_spec": [{"id": "T1", "behaviour": "foo is bold", "test_file": "tests/test_foo.py"},
                         {"id": "T2", "behaviour": "plain stays plain", "test_file": "tests/test_plain.py"}]}
MD_SPLIT = {"tickets": [ticket("Fix `foo` & *bar*", ["a"], summary="First # part", tests=("T1",)),
                        ticket("Then b", ["b"], [0], summary="Second", tests=("T2",))], "why": ""}
RULING = {"parent": 944, "question_id": "cache", "stage": "plan", "kind": "behaviour", "question": "Use the cache?",
          "options": [{"id": "yes", "label": "Yes, cache it"}, {"id": "no", "label": "No cache"}],
          "option_id": "yes", "answer_text": "Yes, cache it", "reason": "It is faster.", "source": "human"}
bodies = ticket_bodies(944, MD_PLAN, MD_SPLIT, [RULING])
DECIDED = ("- Question: Use the cache? Answer: Yes, cache it. Decided by you on #944 when it was split.\n"
           "> It is faster.")
NOTE = "(from the parent plan; background to check against current code)"
BODY_ONE = "\n\n".join([
    "First # part",
    "## Already decided (do not ask again)", DECIDED,
    "## Work", NOTE,
    "- Add `foo` [x] *bold* (files: src/_under_score_.py, docs/#hash.md)\n  - Step: do it\n  - Acceptance: It ships",
    "## Tests", NOTE, "- T1: foo is bold (tests/test_foo.py)",
    "## Interfaces", NOTE,
    "- foo: foo() -> None (src/_under_score_.py)\nOther interfaces in the parent plan:\n- plain: plain() -> int (b.py)",
    "## Out of scope here (sibling tickets)", "- Ticket 2: Then b (comes after this one): Plain",
    "## Goal", "Ship *fast* `now`", "Non-goals:\n- Rewrite `it`",
    "Split from #944.",
])
BODY_TWO = "\n\n".join([
    "Second",
    "## Already decided (do not ask again)", DECIDED,
    "## Work", NOTE, "- Plain (files: b.py)\n  - Step: do it\n  - Acceptance: It ships",
    "## Tests", NOTE, "- T2: plain stays plain (tests/test_plain.py)",
    "## Interfaces", NOTE,
    "- plain: plain() -> int (b.py)\nOther interfaces in the parent plan:\n- foo: foo() -> None (src/_under_score_.py)",
    "## Out of scope here (sibling tickets)",
    "- Ticket 1: Fix `foo` & *bar* (comes before this one): Add `foo` [x] *bold*",
    "## Goal", "Ship *fast* `now`", "Non-goals:\n- Rewrite `it`",
    "Split from #944.",
])
BODIES: List[Tuple[str, bool]] = [
    ("one body per ticket", len(bodies) == 2),
    ("keys are title, body, after, tests, decided",
     all(set(b) == {"title", "body", "after", "tests", "decided"} for b in bodies)),
    ("title with markdown characters comes through unchanged", bodies[0]["title"] == "Fix `foo` & *bar*"),
    ("first body, whole text", bodies[0]["body"] == BODY_ONE),
    ("second body, whole text", bodies[1]["body"] == BODY_TWO),
    ("each result carries its own test ids", [b["tests"] for b in bodies] == [["T1"], ["T2"]]),
    ("each result carries the decided section", [b["decided"] for b in bodies] == [DECIDED, DECIDED]),
    ("after indexes carry over", bodies[0]["after"] == [] and bodies[1]["after"] == [0]),
]
for name, ok in BODIES:
    h.test_result("ticket_bodies: " + name, ok, repr(bodies))

h.summarize_and_exit()
