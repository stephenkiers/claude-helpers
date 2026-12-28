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
NOT_RUN = ("  The full check (`just check`) has not run on this tree. It runs when you choose merge, and a red "
           "stops the merge; a failure leads to a repair and back to the gate.")
NO_SPECS = "  This ticket has no spec tests of its own."
NO_TESTS_CMD = ("  The ticket's own tests were not run on their own (no check.tests is set); they ran only if the "
                "fast check runs them.")
EARLIER = " (an earlier tree, not the one shown)"


def ev(kind: str, mode: str, tree: str, ok: Any = True) -> Dict[str, Any]:
    out: Dict[str, Any] = {"kind": kind, "mode": mode, "tree": tree}
    if ok is not None:
        out["ok"] = ok
    return out


# (name, events, has_spec_files, has_tests_command, expected lines)
CASES: List[Tuple[str, List[Dict[str, Any]], bool, bool, List[str]]] = [
    ("a reused red reads FAILED",
     [ev("check", "full", A, False), ev("check_reused", "full", A, False)], False, False,
     ["  full check FAILED (recorded result reused) on tree aaaaaaaaaaaa", NO_SPECS]),
    ("a reused pass reads passed and says it was reused",
     [ev("check_reused", "full", A, True)], False, False,
     ["  full check passed (recorded result reused) on tree aaaaaaaaaaaa", NO_SPECS]),
    ("a reused event with no ok (old record) counts as passed",
     [ev("check_reused", "fast", A, None)], False, False,
     ["  fast check passed (recorded result reused) on tree aaaaaaaaaaaa", NOT_RUN, NO_SPECS]),
    ("a fast pass on the shown tree with no full result says the full check has not run",
     [ev("check", "fast", A)], False, False,
     ["  fast check passed on tree aaaaaaaaaaaa", NOT_RUN, NO_SPECS]),
    ("a full pass on the shown tree adds no `has not run` line",
     [ev("check", "fast", A), ev("check", "full", A)], False, False,
     ["  fast check passed on tree aaaaaaaaaaaa", "  full check passed on tree aaaaaaaaaaaa", NO_SPECS]),
    ("a full pass on an earlier tree only is marked earlier, plus the `has not run` line",
     [ev("check", "full", A), ev("check", "fast", B)], False, False,
     ["  fast check passed on tree bbbbbbbbbbbb", "  full check passed on tree aaaaaaaaaaaa" + EARLIER, NOT_RUN,
      NO_SPECS]),
    ("tests-1 passing and tests-2 failing on one tree reads tests FAILED",
     [ev("check", "tests", A, True), ev("check", "tests-2", A, False), ev("check", "full", A)], True, True,
     ["  tests check FAILED on tree aaaaaaaaaaaa", "  full check passed on tree aaaaaaaaaaaa"]),
    ("a later green run of every group on a newer tree reads tests passed",
     [ev("check", "tests-2", A, False), ev("check", "tests", B), ev("check", "tests-2", B), ev("check", "full", B)],
     True, True,
     ["  tests check passed on tree bbbbbbbbbbbb", "  full check passed on tree bbbbbbbbbbbb"]),
    ("tests on an earlier tree are marked earlier",
     [ev("check", "tests", A), ev("check", "fast", B)], True, True,
     ["  tests check passed on tree aaaaaaaaaaaa" + EARLIER, "  fast check passed on tree bbbbbbbbbbbb", NOT_RUN]),
    ("no spec files says the ticket has none",
     [ev("check", "fast", A)], False, True,
     ["  fast check passed on tree aaaaaaaaaaaa", NOT_RUN, NO_SPECS]),
    ("spec files without check.tests says they ran only inside the fast check, if at all",
     [ev("check", "fast", A)], True, False,
     ["  fast check passed on tree aaaaaaaaaaaa", NOT_RUN, NO_TESTS_CMD]),
    ("spec files with check.tests but no tests result adds no tests note",
     [ev("check", "fast", A)], True, True,
     ["  fast check passed on tree aaaaaaaaaaaa", NOT_RUN]),
    ("pre_merge, post_merge, merge, install and sweep events are ignored, and do not set the shown tree",
     [ev("check", "fast", A), ev("check", "pre_merge", B, False), ev("check", "post_merge", B, False),
      ev("check", "merge", B), ev("check", "install", B), ev("check", "sweep", B, False),
      ev("check", "tests-x", B, False), {"kind": "heal", "mode": "full", "tree": B, "ok": True}], False, False,
     ["  fast check passed on tree aaaaaaaaaaaa", NOT_RUN, NO_SPECS]),
    ("no events gives no lines",
     [], True, False, []),
    ("only ignored events gives no lines",
     [ev("check", "pre_merge", A), ev("check", "sweep", A)], True, False, []),
]

for name, events, specs, tests_cmd, want in CASES:
    got = check_lines(events, has_spec_files=specs, has_tests_command=tests_cmd, full_command=FULL)
    h.test_result(name, got == want, "\n got: %r\nwant: %r" % (got, want))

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
