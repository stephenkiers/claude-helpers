#!/usr/bin/env python3
"""T26: splitting a parent with an open before-merge step asks which child gets it. The chosen child's body gains
the step under '## Human steps', and no child body holds a stored result. No real model is called: the fake claude
binary answers. The provider is the local one."""

import _test_harness  # noqa: F401  (isolates direct runs)

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flow3_implement_common import TMP, Box  # noqa: E402

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import context, plan_split, repoconfig  # noqa: E402
from scripts.flow3.steps import plan_split_step  # noqa: E402
from scripts.flow3.types import Answer, FlowStop  # noqa: E402

h = Harness("flow3 plan split step human steps")

RESULT = "proj-alpha-123456"
NOW = "2026-12-26T10:00:00+00:00"
DONE_STEP, OPEN_STEP = "Create the cloud project", "Turn on billing"
BODY = ("# Big ticket\n\n\nAdd many things.\n\n## Human steps\n- [ ] %s\n  Bring back: the project ID\n"
        "- [ ] %s (before merge)\n" % (DONE_STEP, OPEN_STEP))
TITLES = ["Split A", "Split B", "Split C"]
CHOSEN = 1  # not the first or the last, so a default placement cannot pass
UNITS = [["u1", "u2", "u3"], ["u4", "u5"], ["u6"]]
SPLIT = {"tickets": [{"title": t, "summary": "A part.", "units": u, "after": [i - 1] if i else [],
                      "tests": [] if i else ["t1"]} for i, (t, u) in enumerate(zip(TITLES, UNITS))],
         "why": "Each part ships alone."}
PLAN = {"goal": "Add many things", "non_goals": [], "acceptance_criteria": [{"id": "c1", "text": "It works"}],
        "units": [dict({"id": "u%d" % i, "title": "Part %d" % i, "files": ["src/m%d.py" % i], "steps": ["do it"],
                        "acceptance": ["c1"]}, **({"after": ["u%d" % (i - 1)]} if i > 1 else {}))
                  for i in range(1, 7)],
        "interfaces": [], "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_m1.py",
                                         "home": "tests/test_m1.py"}]}


def names_child(option, index):
    """True when the card option stands for that child, by its title or its ticket number."""
    text = "%s %s" % (option.get("label"), option.get("consequence"))
    label = str(option.get("label"))
    return TITLES[index] in label or bool(re.search(r"(?i)\bticket %d\b" % (index + 1), label)) or (
        not any(t in label for t in TITLES) and TITLES[index] in text)


class Settle:
    """Answers at once: split on the split card, and the chosen child on the card that names the open step."""

    def __init__(self):
        self.step_cards = []

    def __call__(self, ctx, d, qs, tag, source_role, session):
        answers = {}
        for q in qs:
            option = "split" if q["id"] == plan_split.SPLIT_ID else None
            if option is None and OPEN_STEP in "%s %s" % (q.get("question"), q.get("context")):
                self.step_cards.append(q)
                option = next((o["id"] for o in q["options"] if names_child(o, CHOSEN)), None)
            if option is None:
                return None
            answers[q["id"]] = Answer(question_id=q["id"], option_id=option, text=option, source="human", reason="")
        return answers


def run_split():
    box = Box("split-steps")
    external = repoconfig.external_config_file(box.clone)
    external.parent.mkdir(parents=True, exist_ok=True)
    external.write_text((box.clone / ".claude" / "flow.yaml").read_text())
    issues = TMP / "split-steps-origin.git" / "flow3" / "issues"
    issues.mkdir(parents=True, exist_ok=True)
    (issues / "1.md").write_text(BODY)
    box.script([{"role": "plan_split", "output": SPLIT}, {"role": "plan_split_ready", "output": {"gaps": []}}])
    ctx = context.build(box.flow)

    from scripts.flow3 import human_steps as hs  # imported here so a missing module is reported as a failure
    book = hs.sync(box.flow, ctx.provider.get_issue(1))
    hs.complete(box.flow, book.steps[0].id, RESULT, now=NOW)

    d = {"syn": {"status": "done", "plan": PLAN, "questions": []}, "session": "SYN-SESSION"}
    settle = Settle()
    stop = None
    try:
        plan_split_step.check(ctx, d, settle, lambda dd: box.flow.set_data("plan", dd))
    except FlowStop as exc:
        stop = exc
    filed = (d.get("split") or {}).get("filed") or []
    bodies = [ctx.provider.get_issue(r["number"]).body for r in filed if r.get("number")]
    return hs, settle, stop, bodies


try:
    hs, settle, stop, bodies = run_split()
    cards = settle.step_cards
    h.test_result("T26: one card asks which child gets the open before-merge step, offering each child",
                  len(cards) == 1 and all(any(names_child(o, i) for o in cards[0]["options"]) for i in range(3)),
                  repr(cards))
    h.test_result("T26: the split files all three children", stop is not None and stop.cls == "split"
                  and len(bodies) == 3, repr((stop, len(bodies))))
    placed = [[s.when for s in hs.parse(b)[0] if OPEN_STEP in s.text] for b in bodies]
    h.test_result("T26: only the chosen child has the step under '## Human steps', still before the merge",
                  placed == [[], ["before_merge"], []]
                  and OPEN_STEP in hs.split_body(bodies[CHOSEN])[1], repr(placed))
    h.test_result("T26: no child body contains a stored result",
                  len(bodies) == 3 and not any(RESULT in b for b in bodies), repr(bodies))
except Exception as exc:
    h.test_result("T26 raised", False, repr(exc))

h.summarize_and_exit()
