#!/usr/bin/env python3
"""Tower commands run_anyway and remove_not_fit (#1291): payload validation."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402

from scripts.tower import commands  # noqa: E402

h = Harness("Tower commands: run_anyway and remove_not_fit")

SHA = "0123456789abcdef" * 4


def refusal(kind, payload):
    """The ValueError message validate() raises, or None when it accepts the payload."""
    try:
        commands.validate(kind, payload)
    except ValueError as exc:
        return str(exc)
    return None


ACCEPTED = [
    ("run_anyway", {"issue": 7, "text_sha": SHA}),
    ("remove_not_fit", {"issue": 7}),
]
for kind, payload in ACCEPTED:
    got = refusal(kind, payload)
    h.test_result("T17 %s accepts %r" % (kind, payload), got is None, repr(got))

REFUSED = [
    ("run_anyway", {}),
    ("run_anyway", {"issue": 7}),
    ("run_anyway", {"text_sha": SHA}),
    ("run_anyway", {"issue": "7", "text_sha": SHA}),
    ("run_anyway", {"issue": True, "text_sha": SHA}),
    ("run_anyway", {"issue": 7, "text_sha": None}),
    ("run_anyway", {"issue": 7, "text_sha": 7}),
    ("run_anyway", {"issue": 7, "text_sha": ""}),
    ("run_anyway", {"issue": 7, "text_sha": SHA[:-1]}),
    ("run_anyway", {"issue": 7, "text_sha": SHA + "0"}),
    ("run_anyway", {"issue": 7, "text_sha": "g" * 64}),
    ("run_anyway", {"issue": 7, "text_sha": SHA + "\n"}),
    ("run_anyway", None),
    ("remove_not_fit", {}),
    ("remove_not_fit", {"issue": "7"}),
    ("remove_not_fit", {"issue": True}),
    ("remove_not_fit", {"issue": None}),
    ("remove_not_fit", None),
]
for kind, payload in REFUSED:
    got = refusal(kind, payload)
    # "unknown command kind" does not count: the kind must exist and refuse the payload itself.
    h.test_result("T17 %s refuses %r" % (kind, payload),
                  got is not None and "unknown command kind" not in got, repr(got))

h.summarize_and_exit()
