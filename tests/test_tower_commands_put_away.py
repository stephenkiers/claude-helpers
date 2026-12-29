#!/usr/bin/env python3
"""Tower command queue: validation of the abandon (put away) payload (T16)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.tower import commands  # noqa: E402

h = Harness("Tower abandon command validation")

TOKEN = "0123456789ab"
FULL = {"issue": 1, "yes": True, "expect": TOKEN, "drop_steps": True}


def refusal_of(payload):
    """The validation error for an abandon payload, or None when it is accepted."""
    try:
        commands.validate("abandon", dict(payload))
    except ValueError as exc:
        return str(exc)
    return None


for payload in ({"issue": 1}, FULL, dict(FULL, yes=False, drop_steps=False), dict(FULL, close_issue=True),
                dict(FULL, close_issue=False)):
    error = refusal_of(payload)
    h.test_result("abandon accepts %r" % (payload,), error is None, str(error))

BAD = [("expect", bad) for bad in (
    "",
    TOKEN[:-1],           # too short
    TOKEN + "c",          # too long
    TOKEN.upper(),        # not lowercase
    "0123456789ag",       # not hex
    TOKEN + "\n",         # trailing newline
    123456789012,         # not a string
    [TOKEN],
)]
BAD += [(field, bad) for field in ("yes", "drop_steps", "close_issue") for bad in ("true", "false", 1, 0)]

for field, bad in BAD:
    h.test_result("abandon refuses %s=%r" % (field, bad), refusal_of(dict(FULL, **{field: bad})) is not None)

h.summarize_and_exit()
