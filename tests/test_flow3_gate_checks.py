#!/usr/bin/env python3
"""
Table tests for scripts/flow3/gate_checks.py (#648, #696): the merge gate's Check section, from recorded
events alone.
"""
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.gate_checks import check_lines, test_guard_lines  # noqa: E402
from scripts.testctl import guard  # noqa: E402

h = Harness("flow3 gate checks")

A = "aaaaaaaaaaaaaaaaaaaa"
B = "bbbbbbbbbbbbbbbbbbbb"
FULL = "just check"
NOT_TESTED = ("  NOT TESTED: the full suite (`just check`) has not passed on this tree. It runs when you choose merge, "
              "and a failure means no merge; it leads to a repair and back to the gate.")
RED = ("  NOT TESTED: the full suite (`just check`) FAILED on this tree. Its result decides when you choose merge, "
       "and a failure means no merge; it leads to a repair and back to the gate.")
NO_SPECS = "  This ticket has no spec tests of its own."
NO_TESTS_CMD = "  The ticket's own tests were not run on their own, because check.tests is not set."


def ran(kind: str, verdict: str, tree: str, reused: bool = False) -> str:
    return "  %s check %s%s on tree %s" % (kind, verdict, " (recorded result reused)" if reused else "", tree[:12])


def missing(kind: str, tree: str = "", verdict: str = "") -> str:
    """The line of a kind with no result on the shown tree, with the newest result on another tree if any."""
    return "  %s check not run on this tree%s" % (
        kind, "; on an earlier tree, %s, it %s" % (tree[:12], verdict) if tree else "")


def ev(kind: str, mode: str, tree: str, ok: Any = True) -> Dict[str, Any]:
    out: Dict[str, Any] = {"kind": kind, "mode": mode, "tree": tree}
    if ok is not None:
        out["ok"] = ok
    return out


def evidence(tree: str, **checks: Any) -> Dict[str, Any]:
    """Ship's record: each named check with its verdict on `tree`."""
    return {"tree": tree, "head": "h", "uncollected": [],
            "checks": {k: {"ok": ok, "tree": tree, "reused": False, "command": k} for k, ok in checks.items()}}


# (name, events, has_spec_files, has_tests_command, expected lines), all with A as the shown tree
CASES: List[Tuple[str, List[Dict[str, Any]], bool, bool, List[str]]] = [
    ("a reused red reads FAILED",
     [ev("check", "full", A, False), ev("check_reused", "full", A, False)], False, False,
     [RED, missing("fast"), ran("full", "FAILED", A, True), NO_SPECS]),
    ("a reused pass reads passed and says it was reused",
     [ev("check_reused", "full", A, True)], False, False,
     [missing("fast"), ran("full", "passed", A, True), NO_SPECS]),
    ("a reused event with no ok (old record) proves nothing, so the check was not run on this tree",
     [ev("check_reused", "fast", A, None), ev("check_reused", "full", A, None)], False, False,
     [NOT_TESTED, missing("fast"), missing("full"), NO_SPECS]),
    ("a reused event with no ok does not hide the red before it",
     [ev("check", "fast", A, False), ev("check_reused", "fast", A, None)], False, False,
     [NOT_TESTED, ran("fast", "FAILED", A), missing("full"), NO_SPECS]),
    ("a fast pass on the shown tree with no full result is NOT TESTED",
     [ev("check", "fast", A)], False, False,
     [NOT_TESTED, ran("fast", "passed", A), missing("full"), NO_SPECS]),
    ("a full pass on the shown tree has no NOT TESTED line",
     [ev("check", "fast", A), ev("check", "full", A)], False, False,
     [ran("fast", "passed", A), ran("full", "passed", A), NO_SPECS]),
    ("a full pass on another tree is only extra information, also when it is the newest event",
     [ev("check", "fast", A), ev("check", "full", B)], False, False,
     [NOT_TESTED, ran("fast", "passed", A), missing("full", B, "passed"), NO_SPECS]),
    ("a newer result on another tree does not hide the result on the shown tree",
     [ev("check", "full", A), ev("check", "full", B, False)], False, False,
     [missing("fast"), ran("full", "passed", A), NO_SPECS]),
    ("a red on another tree never reads FAILED for the shown one",
     [ev("check", "full", B, False)], False, False,
     [NOT_TESTED, missing("fast"), missing("full", B, "failed"), NO_SPECS]),
    ("tests-1 passing and tests-2 failing on one tree reads tests FAILED",
     [ev("check", "tests", A, True), ev("check", "tests-2", A, False), ev("check", "full", A)], True, True,
     [ran("tests", "FAILED", A), missing("fast"), ran("full", "passed", A)]),
    ("a later green run of every group on the shown tree reads tests passed",
     [ev("check", "tests-2", B, False), ev("check", "tests", A), ev("check", "tests-2", A), ev("check", "full", A)],
     True, True,
     [ran("tests", "passed", A), missing("fast"), ran("full", "passed", A)]),
    ("tests on an earlier tree are not run on this tree, and the earlier verdict covers every group",
     [ev("check", "tests-2", B, False), ev("check", "tests", B), ev("check", "fast", A)], True, True,
     [NOT_TESTED, missing("tests", B, "failed"), ran("fast", "passed", A), missing("full")]),
    ("no spec files says the ticket has none",
     [ev("check", "fast", A)], False, True,
     [NOT_TESTED, ran("fast", "passed", A), missing("full"), NO_SPECS]),
    ("spec files without check.tests says why they did not run",
     [ev("check", "fast", A)], True, False,
     [NOT_TESTED, missing("tests"), ran("fast", "passed", A), missing("full"), NO_TESTS_CMD]),
    ("spec files with check.tests but no tests result says they were not run",
     [ev("check", "fast", A)], True, True,
     [NOT_TESTED, missing("tests"), ran("fast", "passed", A), missing("full")]),
    ("pre_merge, post_merge, merge, install and sweep events are ignored",
     [ev("check", "fast", A), ev("check", "pre_merge", A, False), ev("check", "post_merge", A, False),
      ev("check", "merge", A), ev("check", "install", A), ev("check", "sweep", A, False),
      ev("check", "tests-x", A, False), {"kind": "heal", "mode": "full", "tree": A, "ok": True}], False, False,
     [NOT_TESTED, ran("fast", "passed", A), missing("full"), NO_SPECS]),
    ("no events still says NOT TESTED",
     [], True, False, [NOT_TESTED, missing("tests"), missing("fast"), missing("full"), NO_TESTS_CMD]),
    ("an event with no tree proves nothing about the shown one",
     [ev("check", "full", "")], False, False, [NOT_TESTED, missing("fast"), missing("full"), NO_SPECS]),
]

for name, events, specs, tests_cmd, want in CASES:
    got = check_lines(events, shown_tree=A, has_spec_files=specs, has_tests_command=tests_cmd, full_command=FULL)
    h.test_result(name, got == want, "\n got: %r\nwant: %r" % (got, want))

# #1166: ship's evidence record is read first; it counts only for the tree it names
RECORDS: List[Tuple[str, List[Dict[str, Any]], Dict[str, Any], str, List[str]]] = [
    ("the record's verdicts are used when it is for the shown tree",
     [], evidence(A, fast=True, tests=True), A,
     [NOT_TESTED, ran("tests", "passed", A), ran("fast", "passed", A), missing("full")]),
    ("a red in the record reads FAILED",
     [ev("check", "tests", A)], evidence(A, fast=True, tests=False), A,
     [NOT_TESTED, ran("tests", "FAILED", A), ran("fast", "passed", A), missing("full")]),
    ("a record for another tree counts for nothing, and the events decide",
     [ev("check", "fast", A, False)], evidence(B, fast=True, tests=True), A,
     [NOT_TESTED, missing("tests"), ran("fast", "FAILED", A), missing("full")]),
    ("an unreadable shown tree matches no result",
     [ev("check", "full", A)], evidence(A, fast=True, tests=True), "",
     [NOT_TESTED, "  The tree of the pull request's head could not be read, so no recorded result is matched to it.",
      missing("tests"), missing("fast"), missing("full", A, "passed")]),
    ("a malformed record is ignored",
     [ev("check", "fast", A)], {"checks": {"fast": None, "tests": 3}, "tree": A}, A,
     [NOT_TESTED, ran("fast", "passed", A), missing("full"), NO_SPECS]),
]
for name, events, rec, tree, want in RECORDS:
    got = check_lines(events, shown_tree=tree, evidence=rec, has_spec_files=False, has_tests_command=True,
                      full_command=FULL)
    h.test_result("#1166: " + name, got == want, "\n got: %r\nwant: %r" % (got, want))

for ok, shown in ((False, True), (None, True), (True, False)):
    rec = evidence(A, fast=True)
    rec["checks"]["collect"] = {"ok": ok, "tree": A, "reused": False, "command": "c", "summary": "the\nsummary"}
    got = check_lines([], shown_tree=A, evidence=rec, has_spec_files=False, has_tests_command=True, full_command=FULL)
    h.test_result("#1166: a collect answer of %s is %s" % (ok, "shown on one line" if shown else "not shown"),
                  ("  Does the full suite run the ticket's test files: the summary" in got) == shown, repr(got))

# #1077: the `Tests added (inform only)` section
got = test_guard_lines(None, "git failed:\n  bad revision")
h.test_result("#1077: a guard error is one line naming the reason",
              got == ["  test guard: unavailable (git failed: bad revision)"], repr(got))
unit = {"id": "tests/test_a.py::test_x", "size": "large", "why": "calls subprocess.run", "doc_only": 0,
        "patches": 0, "lines": 5}
report = guard.evaluate([unit], [], 5, 100, [], guard.GuardConfig(), {})
got = test_guard_lines(report)
h.test_result("#1077: a report renders indented, with the unit counts first and one line per cap",
              got[0] == "  1 new test unit(s): 0 small, 1 large; 0 changed"
              and sum(1 for ln in got if ln.startswith("  large ") or ln.startswith("  ratio ")) == 2
              and "    large: tests/test_a.py::test_x (calls subprocess.run)" in got, "\n".join(got))

h.summarize_and_exit()
