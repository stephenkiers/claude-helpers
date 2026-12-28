#!/usr/bin/env python3
"""Behaviour tests for the #1291 review fixes: which stops the check lets through, a written answer that
re-judges to not_fit, and the card refusing a verdict it has no card for."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import heal, human_steps, questions, suitability  # noqa: E402
from scripts.flow3.steps import worktree  # noqa: E402
from scripts.flow3.types import STOP_CLASSES, FlowStop  # noqa: E402

h = Harness("flow3 suitability fixes")

# r0-12: only limit, budget, held and shutdown stops pass through judge; every other class is unsure/check_failed
PASS_THROUGH = ("limit", "budget", "held", "shutdown")
CTX = SimpleNamespace(repo_root=Path("."))
real_call = heal.call


def judge_with_stop(cls):
    def boom(ctx, spec):
        raise FlowStop(cls, "it stopped")
    heal.call = boom  # type: ignore[assignment]
    try:
        return suitability.judge(CTX, "Title\n\nBody", False)  # type: ignore[arg-type]
    except FlowStop as exc:
        return exc
    finally:
        heal.call = real_call  # type: ignore[assignment]


for cls in STOP_CLASSES:
    got = judge_with_stop(cls)
    if cls in PASS_THROUGH:
        ok = isinstance(got, FlowStop) and got.cls == cls
    else:
        ok = (isinstance(got, suitability.Judgement) and got.verdict == "unsure" and got.cause == "check_failed")
    h.test_result("judge: %s stop %s" % (cls, "propagates" if cls in PASS_THROUGH else "becomes unsure/check_failed"),
                  ok, "got %r" % (got,))

# r0-14: a written answer that re-judges to not_fit stops the ticket as not for flow3
NOT_FIT = suitability.Judgement("not_fit", "investigation", "It asks why the job is slow.", (), "")
parked = []
saved = []
events = []
FLOW = SimpleNamespace(event=lambda *a, **k: events.append((a, k)), get=lambda k: "T")
ACTX = SimpleNamespace(flow=FLOW, issue=7)
orig = (suitability.judge, suitability.write, questions.save_human_cards, human_steps.leave_gate)
human_steps.leave_gate = lambda *a, **k: None  # type: ignore[assignment]  # the stand-in flow has no state file
suitability.write = lambda flow, rec, **k: saved.append(rec)  # type: ignore[assignment]
questions.save_human_cards = lambda *a, **k: parked.append(a)  # type: ignore[assignment]
ISSUE = SimpleNamespace(body="")  # the issue body carries no "## Human steps" section
REC = {"state": "judged", "text_sha": "abc", "verdict": "unsure", "ticket_kind": None, "reason": "", "steps": []}
try:
    suitability.judge = lambda *a, **k: NOT_FIT  # type: ignore[assignment]
    try:
        got = worktree._answered(ACTX, ISSUE, REC, "text", False, "abc", SimpleNamespace(option_id="", text="it is a study"), 0)  # type: ignore[arg-type]
    except FlowStop as exc:
        got = exc
    ok = isinstance(got, FlowStop) and got.cls == "not_fit" and "investigation" in got.reason and not parked
    h.test_result("written answer re-judging to not_fit stops as not_fit, no card", ok, "got %r parked %r" % (got, parked))
    h.test_result("the not_fit verdict is stored before the stop", bool(saved) and saved[-1]["verdict"] == "not_fit")

    unsure = suitability.Judgement("unsure", None, "unclear", (), "model")
    suitability.judge = lambda *a, **k: unsure  # type: ignore[assignment]
    got = worktree._answered(ACTX, ISSUE, REC, "text", False, "abc", SimpleNamespace(option_id="", text="hmm"), 0)  # type: ignore[arg-type]
    h.test_result("written answer re-judging to unsure parks the card again",
                  got is not None and got.kind == "needs_human" and len(parked) == 1, "got %r" % (got,))
finally:
    suitability.judge, suitability.write, questions.save_human_cards, human_steps.leave_gate = orig  # type: ignore[assignment]

# r0-16: the card refuses any verdict other than unsure or has_human_steps
CARD_CTX = SimpleNamespace(flow=SimpleNamespace(get=lambda k: "T"), issue=7)
for verdict in ("fit", "not_fit"):
    j = suitability.Judgement(verdict, "experiment" if verdict == "not_fit" else None, "r", (), "")  # type: ignore[arg-type]
    try:
        worktree._check_card(CARD_CTX, j)  # type: ignore[arg-type]
        ok = False
    except ValueError:
        ok = True
    h.test_result("_check_card refuses a %s verdict" % verdict, ok)
for verdict, steps in (("unsure", ()), ("has_human_steps", ({"do": "sign it", "bring_back": "", "when": "before_build"},))):
    j = suitability.Judgement(verdict, None, "r", steps, "")  # type: ignore[arg-type]
    try:
        card = worktree._check_card(CARD_CTX, j)  # type: ignore[arg-type]
        ok = card["id"] == worktree.SUITABILITY_CARD and card["human_only"] is True
    except ValueError:
        ok = False
    h.test_result("_check_card builds a card for %s" % verdict, ok)

h.summarize_and_exit()
