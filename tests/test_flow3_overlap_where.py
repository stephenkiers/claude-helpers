#!/usr/bin/env python3
"""The file overlap check reads a finding's location of several words (#1485)."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.steps.plan_beyond import overlapping, pending  # noqa: E402

h = Harness("flow3 overlap check on a location of several words")

PLANNED = ["src/export.py", "lib"]

# (where, planned files, expected)
TABLE = [
    # A location of several words that names a planned file.
    ("src/export.py, _some_function", PLANNED, ["src/export.py"]),
    ("the check in `src/export.py:12`, near the top.", PLANNED, ["src/export.py"]),
    ("(src/export.py::run) and its caller", PLANNED, ["src/export.py"]),
    ("export.py", PLANNED, ["src/export.py"]),
    # Nothing that can be checked.
    ("the retry loop in the exporter", PLANNED, None),
    ("the parser, e.g. the date one", PLANNED, None),
    ("reading and/or writing the rows", PLANNED, None),
    ("the lib we use for parsing", PLANNED, None),
    ("docs/a.md, _some_function", PLANNED, None),
    ("the check in `docs/a.md:3` and docs/b.md", PLANNED, None),
    # No planned files: nothing to check against.
    ("src/export.py", [], None),
    ("src", [], None),
    ("docs/a.md", [], None),
    ("src/export.py, _some_function", [], None),
    # One-word locations.
    ("src/export.py:12", PLANNED, ["src/export.py"]),
    ("src", PLANNED, ["src/export.py"]),
    ("lib/x.py", PLANNED, ["lib"]),
    ("docs/a.md", PLANNED, []),
]
for where, files, want in TABLE:
    got = overlapping(where, files)
    h.test_result("overlapping(%r, %r) -> %r" % (where, files, want), got == want, repr(got))


def file_start_text(where, files):
    """The consequence of the file_start option on the card built for a finding at `where`."""
    d = {"beyond": {"B1": {"finding": "The export drops rows.", "where": where, "recommended": "fix_here"}},
         "syn": {"plan": {"units": [{"files": files}]}}}
    card = pending(d, issue=7)[0]
    return {o["id"]: o for o in card["options"]}["file_start"]["consequence"]


text = file_start_text("src/export.py, _some_function", PLANNED)
h.test_result("the card warns about a planned file named among several words",
              "Warning: this plan also changes src/export.py, so the two may conflict." in text
              and "Could not check" not in text, text)

text = file_start_text("src/export.py", [])
h.test_result("the card says it could not check when there are no planned files",
              "Could not check for file overlap." in text, text)

h.summarize_and_exit()
