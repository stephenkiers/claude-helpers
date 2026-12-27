#!/usr/bin/env python3
"""Behaviour tests for suitability.derive (scripts/flow3/suitability.py): model output to verdict."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import suitability  # noqa: E402

h = Harness("flow3 suitability derive")
REASON = "It asks why the nightly job is slow."
STEP = {"do": "Rotate the API key in the vendor console", "bring_back": "the new key id", "when": "before_build"}


def raw(kind: Any, reason: str = REASON, steps: Any = ()) -> dict:
    return {"ticket_kind": kind, "reason": reason, "steps": list(steps)}


def check(name: str, payload: Any, verdict: str, cause: str, **fields: Any) -> None:
    j = suitability.derive(payload)
    got = {key: getattr(j, key) for key in ("verdict", "cause", *fields)}
    want = {"verdict": verdict, "cause": cause, **fields}
    h.test_result(name, got == want, "got %r, want %r" % (got, want))


# each legal kind maps to its verdict
check("build is fit", raw("build"), "fit", "", ticket_kind="build")
for kind in ("experiment", "investigation"):
    check("%s is not_fit" % kind, raw(kind), "not_fit", "", ticket_kind=kind, reason=REASON)
check("human_action is not_fit and keeps its steps", raw("human_action", steps=[STEP]), "not_fit", "",
      ticket_kind="human_action", reason=REASON, steps=(STEP,))
check("mixed has human steps", raw("mixed", steps=[STEP]), "has_human_steps", "",
      ticket_kind="mixed", steps=(STEP,))
check("model unsure is unsure with cause model", raw("unsure"), "unsure", "model")

# every illegal combination is unsure / check_failed, never not_fit
for name, payload in [
    ("unknown kind", raw("research")),
    ("experiment with an empty reason", raw("experiment", reason="")),
    ("investigation with an empty reason", raw("investigation", reason="")),
    ("human_action with an empty reason", raw("human_action", reason="")),
    ("mixed with no steps", raw("mixed")),
    ("None instead of a mapping", None),
    ("list instead of a mapping", ["investigation"]),
    ("string instead of a mapping", "investigation"),
]:
    check("%s is unsure, check_failed" % name, payload, "unsure", "check_failed")

h.summarize_and_exit()
