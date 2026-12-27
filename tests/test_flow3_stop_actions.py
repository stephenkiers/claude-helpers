#!/usr/bin/env python3
"""The closed table of stop actions (#1397, #1398), and the per-ticket budget raise that one of them runs."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import stop_actions, stop_copy  # noqa: E402

h = Harness("flow3 stop actions")

BUDGET = "spend 21.40 USD reached the hard ceiling of 20.00 USD, set in the flow.yaml outside the repo"


def kinds(actions):
    return [a["kind"] for a in actions]


def pick(actions):
    return [a["kind"] for a in actions if a["recommended"]]


def by_kind(actions, kind):
    return next((a for a in actions if a["kind"] == kind), {})


def test_every_class():
    bad = []
    for cls in stop_copy.CLASSES + ("a-class-from-the-future", ""):
        acts = stop_actions.actions_for(cls, "")
        shaped = all(set(a) >= {"kind", "label", "effect", "recommended"} and a["label"] and a["effect"]
                     and a["kind"] in stop_actions.KINDS for a in acts)
        if not (shaped and set(kinds(acts)) & stop_actions.FORWARD and len(pick(acts)) == 1
                and len(set(kinds(acts))) == len(acts)):
            bad.append((cls, acts))
    h.test_result("every stop class has a forward action and exactly one recommendation", not bad, str(bad))
    h.test_result("no class falls back to the generic list by accident",
                  set(stop_actions.known_classes()) == set(stop_copy.CLASSES), str(stop_actions.known_classes()))


def test_class_specifics():
    died = kinds(stop_actions.actions_for(stop_copy.DRIVER_DIED))
    h.test_result("a dead driver offers only what flow3 accepts for a running flow", died == ["resume", "claude_prompt"],
                  str(died))
    merged = stop_actions.actions_for("merge", "PR #5 was already merged")
    h.test_result("an already-merged stop recommends putting it away", pick(merged) == ["abandon"], str(merged))
    offered = [c for c in stop_copy.CLASSES if "raise_budget" in kinds(stop_actions.actions_for(c))]
    h.test_result("a budget raise is offered on a budget stop only", offered == ["budget"], str(offered))


def test_budget():
    raise_ = by_kind(stop_actions.actions_for("budget", BUDGET), "raise_budget")
    h.test_result("the raise names the limit and spend and suggests a higher limit",
                  raise_["usd"] == 33.0 and "$20.00" in raise_["effect"] and "$21.40" in raise_["effect"], str(raise_))
    after = stop_actions.actions_for("budget", BUDGET, raised_usd=40.0)
    h.test_result("once raised, the card recommends resuming and suggests above the raised limit",
                  pick(after) == ["resume"] and by_kind(after, "raise_budget")["usd"] == 60.0, str(after))


def test_own_actions():
    own = [
        {"kind": "resume_note", "label": "Retry with the smaller fix", "effect": "Uses the helper.",
         "recommended": True, "note": "Use the existing helper."},
        {"kind": "delete_branch", "label": "Delete the branch", "effect": "Removes it.", "recommended": True},
    ]
    acts = stop_actions.actions_for("check", "", {"actions": own})
    h.test_result("a stop's valid action comes first, with its note, and takes the recommendation",
                  acts[0]["kind"] == "resume_note" and acts[0]["note"] == "Use the existing helper."
                  and pick(acts) == ["resume_note"], str(acts[:1]))
    h.test_result("a stop's own effect cannot replace what the table says the button does",
                  acts[0]["effect"].startswith(stop_actions.KINDS["resume_note"][1]), acts[0]["effect"])
    unknown = by_kind(acts, "delete_branch")
    h.test_result("an unknown kind keeps its label, is marked unknown and is never recommended",
                  unknown.get("unknown") is True and unknown["label"] == "Delete the branch"
                  and unknown["recommended"] is False, str(unknown))
    h.test_result("the class defaults still follow", {"recheck", "resume", "abandon"} <= set(kinds(acts)), str(kinds(acts)))


def test_own_actions_refused():
    default = stop_actions.actions_for("budget", BUDGET)
    cases = {
        "not a list": {"kind": "resume"},
        "not an object": ["resume"],
        "no label": [{"kind": "resume"}],
        "label too long": [{"kind": "resume", "label": "x" * (stop_actions.LABEL_MAX + 1)}],
        "control character": [{"kind": "resume", "label": "a\x1b[31mb"}],
        "effect not text": [{"kind": "resume", "label": "Go", "effect": 3}],
        "recommended not a bool": [{"kind": "resume", "label": "Go", "recommended": "yes"}],
        "note on another kind": [{"kind": "resume", "label": "Go", "note": "x"}],
        "amount as text": [{"kind": "raise_budget", "label": "Raise", "usd": "50"}],
        "amount not finite": [{"kind": "raise_budget", "label": "Raise", "usd": float("nan")}],
        "amount a bool": [{"kind": "raise_budget", "label": "Raise", "usd": True}],
        "kind not a slug": [{"kind": "rm -rf /", "label": "Go"}],
    }
    kept = [name for name, own in cases.items()
            if stop_actions.actions_for("budget", BUDGET, {"actions": own}) != default]
    h.test_result("an action with a bad type or an over-long value is dropped", not kept, str(kept))
    held = stop_actions.actions_for("held", "", {"actions": [{"kind": "recheck", "label": "Recheck"}]})
    h.test_result("a stop cannot add a known kind its class refuses", "recheck" not in kinds(held), str(held))


def test_headline():
    ok = stop_actions.headline_for({"headline": " The lockfile is out of date "})
    bad = [stop_actions.headline_for({"headline": v})
           for v in ("", "x" * (stop_actions.HEADLINE_MAX + 1), "two\nlines", 7, None)]
    h.test_result("a stop's own headline is used only as one bounded line",
                  ok == "The lockfile is out of date" and bad == [None] * 5, "%r %r" % (ok, bad))


if __name__ == "__main__":
    test_every_class()
    test_class_specifics()
    test_budget()
    test_own_actions()
    test_own_actions_refused()
    test_headline()
    h.summarize_and_exit()
