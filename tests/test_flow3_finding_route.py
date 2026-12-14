#!/usr/bin/env python3
"""
Table tests for scripts/flow3/finding_route.py (#981 part 1): a review finding is fixed in this PR only when a fix
guard holds, otherwise filed as a follow-up.
"""
import dataclasses
import itertools
import sys
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.finding_route import (  # noqa: E402
    FILE, FIX, OUTSIDE_FILES, OWN_CHANGE, RELATED_LOW, REQUIRED, SEVERITY, WIDENS, Route, Signals, outside_files,
    reason_line, route,
)

h = Harness("flow3 finding route")

# --- route: every combination of the four booleans, crossed with a high, a medium and a low severity --------
for sev, own, req, out, wid in itertools.product(("high", "medium", "low"), (False, True), (False, True),
                                                 (False, True), (False, True)):
    r = route(Signals(severity=sev, own_change=own, required=req, outside_files=out, widens=wid))
    related_low = sev == "low" and not out and not wid
    want_fix = own or req or sev == "high" or related_low
    want_action = FIX if want_fix else FILE
    want_fix_guards = tuple(g for g, on in ((OWN_CHANGE, own), (REQUIRED, req), (SEVERITY, sev == "high"),
                                            (RELATED_LOW, related_low)) if on)
    want_file_guards = tuple(g for g, on in ((OUTSIDE_FILES, out), (WIDENS, wid)) if on)
    want = Route(action=want_action, fix_guards=want_fix_guards, file_guards=want_file_guards,
                 overrode=want_fix and bool(want_file_guards))
    name = "route sev=%s own=%s req=%s outside=%s widens=%s" % (sev, own, req, out, wid)
    h.test_result(name, r == want, "\n got: %r\nwant: %r" % (r, want))


def sig(severity: Optional[str] = "medium", own: bool = False, req: bool = False, out: bool = False,
        wid: bool = False) -> Signals:
    return Signals(severity=severity, own_change=own, required=req, outside_files=out, widens=wid)


# (name, signals, action, overrode)
NAMED: List[Tuple[str, Signals, str, bool]] = [
    ("a low finding inside the PR's files that does not widen is fixed as a related low", sig("low"), FIX, False),
    ("a low finding whose fix is outside the PR's files is filed", sig("low", out=True), FILE, False),
    ("a low finding whose fix widens is filed", sig("low", wid=True), FILE, False),
    ("a medium finding inside the PR's files with no other guard is filed", sig("medium"), FILE, False),
    ("`nit` counts as low", sig("nit"), FIX, False),
    ("` Minor ` counts as low", sig(" Minor "), FIX, False),
    ("a high-severity defect in a file the PR did not change is fixed, overriding the file guard",
     sig("high", out=True), FIX, True),
    ("a medium finding with no guard is filed", sig("medium"), FILE, False),
    ("`Critical` counts as high", sig("Critical"), FIX, False),
    ("` HIGH ` counts as high", sig(" HIGH "), FIX, False),
    ("`urgent` counts as high", sig("urgent"), FIX, False),
    ("`medium` does not count", sig("medium"), FILE, False),
    ("`low` does not count as high: outside files it is filed", sig("low", out=True), FILE, False),
    ("an empty severity does not count", sig(""), FILE, False),
    ("severity None does not count", sig(None), FILE, False),
    ("the text `None` does not count", sig("None"), FILE, False),
    ("an unknown severity does not count", sig("blocker-ish"), FILE, False),
    ("a widening fix with no fix guard is filed", sig("low", wid=True), FILE, False),
    ("a required finding that widens is fixed, overriding", sig("low", req=True, wid=True), FIX, True),
    ("#1118: a high finding beyond the ticket is filed, not fixed for its severity",
     dataclasses.replace(sig("high", out=True), beyond=True), FILE, False),
    ("#1118: a critical finding beyond the ticket is filed", dataclasses.replace(sig("critical"), beyond=True), FILE, False),
    ("#1118: a low beyond the ticket inside the PR's files is still a related low",
     dataclasses.replace(sig("low"), beyond=True), FIX, False),
]
# The related-low rows hold only the related-low guard.
for name, s, want_guards in [("low inside files, not widening", sig("low"), (RELATED_LOW,)),
                             ("low outside files", sig("low", out=True), ()),
                             ("low widening", sig("low", wid=True), ()),
                             ("medium inside files", sig("medium"), ())]:
    got_guards = route(s).fix_guards
    h.test_result("fix guards: " + name, got_guards == want_guards, "got %r, want %r" % (got_guards, want_guards))

for name, s, action, overrode in NAMED:
    r = route(s)
    h.test_result(name, (r.action, r.overrode) == (action, overrode),
                  "got (%r, %r), want (%r, %r)" % (r.action, r.overrode, action, overrode))

# --- outside_files ------------------------------------------------------------------------------------------
# (name, fix files, changed files, expected)
OUTSIDE: List[Tuple[str, List[str], List[str], bool]] = [
    ("an empty fix-file list is not outside", [], ["a.py"], False),
    ("only blank fix files is not outside", ["", "  "], ["a.py"], False),
    ("a `./` prefix on the fix file matches", ["./a.py"], ["a.py"], False),
    ("a `./` prefix on the changed file matches", ["a.py"], ["./a.py"], False),
    ("surrounding spaces match", [" a.py "], ["a.py"], False),
    ("all fix files changed is not outside", ["a.py", "b/c.py"], ["b/c.py", "a.py", "d.py"], False),
    ("one outside among several is outside", ["a.py", "x.py", "b/c.py"], ["a.py", "b/c.py"], True),
    ("nothing changed and one fix file is outside", ["a.py"], [], True),
]
for name, fix, changed, want_out in OUTSIDE:
    got = outside_files(fix, changed)
    h.test_result(name, got == want_out, "got %r, want %r" % (got, want_out))

# --- reason_line --------------------------------------------------------------------------------------------
# (name, signals, expected sentence)
REASONS: List[Tuple[str, Signals, str]] = [
    ("own change", sig(own=True), "fixed in this PR: a defect in the ticket's own change"),
    ("required", sig(req=True), "fixed in this PR: within the ticket's own requirements"),
    ("severity", sig("high"), "fixed in this PR: high severity"),
    ("related low", sig("low"), "fixed in this PR: a low-severity fix inside files this PR already changes"),
    ("several fix guards, in fixed order", sig("critical", own=True, req=True),
     "fixed in this PR: a defect in the ticket's own change; within the ticket's own requirements; high severity"),
    ("override by severity", sig("high", out=True),
     "fixed in this PR although the fix touches files this PR did not change: high severity"),
    ("override of both file guards", sig(own=True, out=True, wid=True),
     "fixed in this PR although the fix touches files this PR did not change and the fix widens behaviour "
     "beyond what the ticket asked for: a defect in the ticket's own change"),
    ("filed for outside files", sig(out=True),
     "filed as a follow-up: the fix touches files this PR did not change"),
    ("filed for widening", sig(wid=True),
     "filed as a follow-up: the fix widens behaviour beyond what the ticket asked for"),
    ("filed with no guard", sig(),
     "filed as a follow-up: outside the ticket's own change and requirements"),
]
for name, s, want_line in REASONS:
    got_line = reason_line(route(s))
    h.test_result("reason_line: " + name, got_line == want_line, "\n got: %r\nwant: %r" % (got_line, want_line))

# The override wording appears exactly when the route overrode a file guard, across every combination.
for sev, own, req, out, wid in itertools.product(("high", "medium", "low"), (False, True), (False, True),
                                                 (False, True), (False, True)):
    r = route(Signals(severity=sev, own_change=own, required=req, outside_files=out, widens=wid))
    line = reason_line(r)
    h.test_result("reason_line override wording iff overrode (sev=%s own=%s req=%s out=%s wid=%s)"
                  % (sev, own, req, out, wid),
                  ("although" in line) == r.overrode and line.startswith(
                      "fixed in this PR" if r.action == FIX else "filed as a follow-up"),
                  "line %r, route %r" % (line, r))

h.summarize_and_exit()
