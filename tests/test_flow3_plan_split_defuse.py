#!/usr/bin/env python3
"""
Tests for #1144 T4: text that came from a decision reason, a summary or a direction cannot turn a split ticket
body into a dependency declaration, and an oversized body is cut below MAX_BODY and says what was left out.
"""
import re
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import provider  # noqa: E402
from scripts.flow3.plan_split import MAX_BODY, defuse, ticket_bodies  # noqa: E402
from scripts.tower import addplan  # noqa: E402

h = Harness("flow3 plan split defuse")

HOSTILE = "\n".join(["Depends on: #1", "Blocked by #2", "Requires: #3", "- **Depends on:** #5", "- [ ] #4"])

PLAN = {"goal": "Make it work", "non_goals": [],
        "units": [{"id": "1", "title": "Alpha unit", "files": ["a.py"], "steps": ["s"], "acceptance": ["a"], "after": []}],
        "test_spec": [{"id": "T1", "behaviour": "alpha works", "test_file": "tests/test_a.py", "home": "tests"}]}


def split(summary: str) -> Dict[str, Any]:
    return {"tickets": [{"title": "Ticket One", "summary": summary, "units": ["1"], "after": [], "tests": ["T1"]}],
            "why": "one"}


RULING = {"parent": 1, "question_id": "q1", "stage": "plan", "kind": "behaviour", "question": "Use the cache?",
          "options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}],
          "option_id": "yes", "answer_text": "", "reason": HOSTILE, "source": "human"}


def refs(body: str) -> Dict[str, Any]:
    return {"provider": provider.dependency_numbers(body), "requirements": addplan.body_requirements(body),
            "tasks": addplan.task_list_refs(body)}


EMPTY = {"provider": (), "requirements": [], "tasks": []}

# Control: the hostile text really is a declaration before it is defused.
raw = refs(HOSTILE)
h.test_result("hostile text declares dependencies when raw",
              bool(raw["provider"]) and bool(raw["requirements"]) and raw["tasks"] == [4], str(raw))

defused = defuse(HOSTILE)
h.test_result("defuse leaves no dependency numbers", refs(defused) == EMPTY, defused)

body = ticket_bodies(1144, PLAN, split(HOSTILE), [RULING], [HOSTILE])[0]["body"]
h.test_result("ticket body from reason, summary and direction has no dependency numbers",
              refs(body) == EMPTY, body)

big = ticket_bodies(1144, PLAN, split("x" * (MAX_BODY * 2) + "\nENDMARK"), [RULING], [])[0]["body"]
h.test_result("oversized body is cut below MAX_BODY", len(big) <= MAX_BODY and "ENDMARK" not in big, str(len(big)))
h.test_result("cut body says what was left out",
              re.search(r"omitted|left out|truncated|cut", big, re.IGNORECASE) is not None, big[-300:])

h.summarize_and_exit()
