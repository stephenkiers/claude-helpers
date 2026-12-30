#!/usr/bin/env python3
"""
Table tests for scripts/flow3/gate_checks.py (#648, #696, #1166): the merge gate's Check section, from recorded
events and the ticket's test record.
"""
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import suite_scan  # noqa: E402
from scripts.flow3.gate_checks import check_lines, test_guard_lines  # noqa: E402
from scripts.testctl import guard  # noqa: E402

h = Harness("flow3 gate checks")

A = "aaaaaaaaaaaaaaaaaaaa"
B = "bbbbbbbbbbbbbbbbbbbb"
FULL = "just check"
NO_SPECS = "This ticket has no spec tests of its own."
NO_TESTS_CMD = "because check.tests is not set"

PASSED, FAILED, NOT_RUN = "passed", "FAILED", "not run on this tree"


def ev(kind: str, mode: str, tree: str, ok: Any = True) -> Dict[str, Any]:
    out: Dict[str, Any] = {"kind": kind, "mode": mode, "tree": tree}
    if ok is not None:
        out["ok"] = ok
    return out


def record(**trees: bool) -> Dict[str, Any]:
    ids = {"a": A, "b": B}
    return {"trees": {ids[k]: {"ok": ok, "files": ["tests/test_t.py"], "command": "python3 tests/test_t.py"}
                      for k, ok in trees.items()}}


def rows(lines: List[str], name: str) -> List[str]:
    """The lines below the banner that are this check's row."""
    others = {"fast", "full", "tests"} - {name}
    body = [ln for ln in lines if not ln.strip().startswith("NOT TESTED")]
    if name != "tests":
        return [ln for ln in body if name in ln.lower()]
    return [ln for ln in body if "tests" in ln.lower() and NO_SPECS not in ln and NO_TESTS_CMD not in ln
            and not any(o in ln.lower() for o in others)]


def state_of(lines: List[str], name: str) -> str:
    """The one state the check's row shows, or "" when there is no row or it is ambiguous."""
    found = rows(lines, name)
    states = [s for s in (PASSED, FAILED, NOT_RUN) if any(s in ln for ln in found)]
    return states[0] if len(states) == 1 else ""


# (name, shown tree, events, ticket-test record, has_spec_files, has_tests_command, row states, note, banner)
# banner: True = the first line must be it, False = it must be absent, None = not pinned here.
CASES: List[Tuple[str, str, List[Dict[str, Any]], Dict[str, Any], bool, bool, Dict[str, str], str, Any]] = [
    ("a reused red reads FAILED",
     A, [ev("check", "full", A, False), ev("check_reused", "full", A, False)], {}, False, False,
     {"full": FAILED}, NO_SPECS, True),
    ("a reused pass reads passed",
     A, [ev("check_reused", "full", A, True)], {}, False, False, {"full": PASSED}, NO_SPECS, None),
    ("a reused event with no ok (old record) is not run",
     A, [ev("check_reused", "fast", A, None)], {}, False, False, {"fast": NOT_RUN}, NO_SPECS, True),
    ("a fast pass on the shown tree with no full result says the full check has not run",
     A, [ev("check", "fast", A)], {}, False, False, {"fast": PASSED, "full": NOT_RUN}, NO_SPECS, True),
    ("a full pass on the shown tree reads passed",
     A, [ev("check", "fast", A), ev("check", "full", A)], {}, False, False,
     {"fast": PASSED, "full": PASSED}, NO_SPECS, False),
    ("a full pass on an earlier tree only is not run on this tree",
     B, [ev("check", "full", A), ev("check", "fast", B)], {}, False, False,
     {"fast": PASSED, "full": NOT_RUN}, NO_SPECS, True),
    ("tests-1 passing and tests-2 failing on one tree reads tests FAILED",
     A, [ev("check", "tests", A, True), ev("check", "tests-2", A, False), ev("check", "full", A)],
     record(a=False), True, True, {"tests": FAILED, "full": PASSED}, "", None),
    ("a later green run of every group on a newer tree reads tests passed",
     B, [ev("check", "tests-2", A, False), ev("check", "tests", B), ev("check", "tests-2", B),
         ev("check", "full", B)], record(a=False, b=True), True, True,
     {"tests": PASSED, "full": PASSED}, "", None),
    ("tests on an earlier tree are not run on this tree",
     B, [ev("check", "tests", A), ev("check", "fast", B)], record(a=True), True, True,
     {"tests": NOT_RUN, "fast": PASSED}, "", True),
    ("no spec files says the ticket has none",
     A, [ev("check", "fast", A)], {}, False, True, {"fast": PASSED}, NO_SPECS, True),
    ("spec files without check.tests says why they were not run on their own",
     A, [ev("check", "fast", A)], {}, True, False, {"fast": PASSED}, NO_TESTS_CMD, True),
    ("spec files with check.tests but no tests result reads tests not run",
     A, [ev("check", "fast", A)], {}, True, True, {"tests": NOT_RUN, "fast": PASSED}, "", True),
    ("pre_merge, post_merge, merge, install and sweep events are ignored",
     A, [ev("check", "fast", A), ev("check", "pre_merge", B, False), ev("check", "post_merge", B, False),
         ev("check", "merge", B), ev("check", "install", B), ev("check", "sweep", B, False),
         ev("check", "tests-x", B, False), {"kind": "heal", "mode": "full", "tree": B, "ok": True}],
     {}, False, False, {"fast": PASSED, "full": NOT_RUN}, NO_SPECS, True),
]

for name, shown, events, tickets, specs, tests_cmd, states, note, banner in CASES:
    lines = check_lines(events, shown_tree=shown, evidence={}, ticket_tests=tickets, full_on_record=False,
                        has_spec_files=specs, has_tests_command=tests_cmd, full_command=FULL)
    text = "\n".join(lines)
    got = {row: state_of(lines, row) for row in states}
    ok = got == states and (not note or note in text)
    if banner is True:
        ok = ok and bool(lines) and lines[0].strip().startswith("NOT TESTED")
    elif banner is False:
        ok = ok and "NOT TESTED" not in text
    h.test_result(name, ok, "states got %r want %r\n%s" % (got, states, text))

for name, events in (("no events never reads passed", []),
                     ("only ignored events never read passed",
                      [ev("check", "pre_merge", A), ev("check", "sweep", A)])):
    lines = check_lines(events, shown_tree=A, evidence={}, ticket_tests={}, full_on_record=False,
                        has_spec_files=True, has_tests_command=False, full_command=FULL)
    h.test_result(name, not any(PASSED in ln for ln in lines), "\n".join(lines))

def gate_run(evidence: Dict[str, Any], shown: str = A) -> List[str]:
    return check_lines([], shown_tree=shown, evidence=evidence, ticket_tests={}, full_on_record=False,
                       has_spec_files=True, has_tests_command=True, full_command=FULL)


COLLECT_OK = {"tree": A, "checks": {"collect": {"ok": True, "summary": "3 collected"}}, "uncollected": []}
COLLECT_BAD = {"tree": A, "checks": {"collect": {"ok": False, "summary": "1 error"}},
               "uncollected": ["tests/test_broken.py"]}
COLLECT_NONE = {"tree": A, "checks": {"collect": {"ok": None, "summary": "timed out"}}, "uncollected": []}
UNSYNCED = {"tree": A, "checks": {}, "base_synced": False}
COLLECT_LINES = ("collection:", "not synced with its base")
for name, evidence, want, absent in (
        ("collect ok True says all files were collected", COLLECT_OK,
         "collection: all of the ticket's test files were collected", "collection: files not collected"),
        ("collect ok False names the uncollected file", COLLECT_BAD,
         "collection: files not collected: tests/test_broken.py", "all of the ticket's test files"),
        ("collect ok None says it could not be checked", COLLECT_NONE,
         "collection: could not be checked: timed out", "all of the ticket's test files"),
        ("base_synced False prints the not-synced note", UNSYNCED,
         "the branch was not synced with its base when this was checked", "collection:")):
    lines = gate_run(evidence)
    text = "\n".join(lines)
    h.test_result(name, want in text and absent not in text, text)

for name, evidence in (("collect ok True is not printed for another tree", dict(COLLECT_OK, tree=B)),
                       ("collect ok False is not printed for another tree", dict(COLLECT_BAD, tree=B)),
                       ("base_synced False is not printed for another tree", dict(UNSYNCED, tree=B))):
    text = "\n".join(gate_run(evidence))
    h.test_result(name, not any(part in text for part in COLLECT_LINES), text)

# The exact section: the tree id, the reused label, the earlier-tree wording, and no extra lines.
NOT_TESTED = ("  NOT TESTED: the full suite (`just check`) %s. It must pass right before merging; a failure means no "
              "merge and goes back to the gate.")
NO_FULL = NOT_TESTED % "has no green result on this tree"
RED_FULL = NOT_TESTED % "FAILED on this tree"
NO_SPECS_LINE = "  This ticket has no spec tests of its own."
FAST_A, NO_FAST = "  fast check passed on tree aaaaaaaaaaaa", "  fast check not run on this tree"
FULL_A, NOT_FULL = "  full check passed on tree aaaaaaaaaaaa", "  full check not run on this tree"
EARLIER_A = "; on an earlier tree, aaaaaaaaaaaa, it was green"
EXACT: List[Tuple[str, str, List[Dict[str, Any]], Dict[str, Any], bool, bool, List[str]]] = [
    ("exact: a reused red", A, [ev("check", "full", A, False), ev("check_reused", "full", A, False)], {}, False, False,
     [RED_FULL, NO_FAST, "  full check FAILED (recorded result reused) on tree aaaaaaaaaaaa", NO_SPECS_LINE]),
    ("exact: a reused pass says it was reused", A, [ev("check_reused", "full", A, True)], {}, False, False,
     [NO_FAST, "  full check passed (recorded result reused) on tree aaaaaaaaaaaa", NO_SPECS_LINE]),
    ("exact: a fast pass with no full result", A, [ev("check", "fast", A)], {}, False, False,
     [NO_FULL, FAST_A, NOT_FULL, NO_SPECS_LINE]),
    ("exact: a full pass", A, [ev("check", "fast", A), ev("check", "full", A)], {}, False, False,
     [FAST_A, FULL_A, NO_SPECS_LINE]),
    ("exact: a full pass on an earlier tree only", B, [ev("check", "full", A), ev("check", "fast", B)], {}, False, False,
     [NO_FULL, "  fast check passed on tree bbbbbbbbbbbb", NOT_FULL + EARLIER_A, NO_SPECS_LINE]),
    ("exact: ticket tests red", A, [ev("check", "full", A)], record(a=False), True, True,
     ["  tests check FAILED on tree aaaaaaaaaaaa", NO_FAST, FULL_A]),
    ("exact: tests on an earlier tree", B, [ev("check", "tests", A), ev("check", "fast", B)], record(a=True), True,
     True, [NO_FULL, "  tests check not run on this tree", "  fast check passed on tree bbbbbbbbbbbb", NOT_FULL]),
    ("exact: spec files without check.tests", A, [ev("check", "fast", A)], {}, True, False,
     [NO_FULL, "  tests check not run on this tree", FAST_A, NOT_FULL,
      "  The ticket's own tests were not run on their own, because check.tests is not set."]),
]
for name, shown, events, tickets, specs, tests_cmd, want in EXACT:
    lines = check_lines(events, shown_tree=shown, evidence={}, ticket_tests=tickets, full_on_record=False,
                        has_spec_files=specs, has_tests_command=tests_cmd, full_command=FULL)
    h.test_result(name, lines == want, "\n got: %r\nwant: %r" % (lines, want))

# A reused ticket-test result is marked, and a wholly skipped ticket file is named as skipped.
for name, extra, want_line in (
        ("a reused ticket-test result is marked", {"reused": True},
         "  tests check passed (recorded result reused) on tree aaaaaaaaaaaa"),
        ("a wholly skipped ticket file is named", {"reused": False, "skipped_files": ["tests/test_t.py"]},
         "  tests check passed on tree aaaaaaaaaaaa; skipped, so their tests did not run: tests/test_t.py")):
    lines = check_lines([], shown_tree=A, evidence={"tree": A, "checks": {"tests": dict({"ok": True}, **extra)}},
                        ticket_tests=record(a=True), full_on_record=False, has_spec_files=True,
                        has_tests_command=True, full_command=FULL)
    h.test_result(name, want_line in lines, "\n".join(lines))

T = "tests/test_t.py"
for name, output, state in (
        ("all skipped, progress line", "tests/test_t.py ss   [100%]\n", "skipped"),
        ("all skipped, verbose", "tests/test_t.py::test_a SKIPPED (no db)  [100%]\n", "skipped"),
        ("all skipped, vitest", " ↓ tests/test_t.py (2 tests | 2 skipped)\n", "skipped"),
        ("some skipped", "tests/test_t.py s.   [100%]\n", "seen"),
        ("summary-only skip in a run that lists files is skipped, though another file passed",
         "tests/test_other.py . [100%]\nSKIPPED [1] tests/test_t.py:3: why\n1 passed, 1 skipped in 0.01s\n", "skipped"),
        ("module skip in a run that lists files is skipped",
         "tests/test_other.py . [100%]\nSKIPPED [1] tests/test_t.py:3: why\n1 skipped in 0.01s\n", "skipped")):
    got = suite_scan.scan([T], output)
    h.test_result("suite scan: " + name, got.state == state, repr(got))

# With no file named, scan says "assumed"; ticket_skips must not call a partly skipped file skipped.
with tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp) / "out.txt"
    out.write_text(".s [100%]\nSKIPPED [1] tests/test_t.py:3: why\n1 passed, 1 skipped in 0.01s\n", encoding="utf-8")
    run_events = [{"kind": "check", "mode": "tests", "ok": True, "tree": A, "output": str(out),
                   "command": "python3 tests/test_t.py"}]
    h.test_result("ticket skips: partly skipped with no file names is not skipped",
                  suite_scan.ticket_skips([T], A, run_events) == [], repr(suite_scan.ticket_skips([T], A, run_events)))

# A green full event recorded with an older check command does not count as the full check.
old_green = {"kind": "check", "mode": "full", "tree": A, "ok": True, "command": "old-command"}
lines = check_lines([old_green], shown_tree=A, evidence={}, ticket_tests={}, full_on_record=False,
                    has_spec_files=False, has_tests_command=False, full_command=FULL)
h.test_result("a green full event with an old command keeps the NOT TESTED banner",
              bool(lines) and lines[0].startswith("  NOT TESTED") and "full check not run on this tree" in "\n".join(lines),
              "\n".join(lines))
current_green = dict(old_green, command=FULL)
lines = check_lines([current_green], shown_tree=A, evidence={}, ticket_tests={}, full_on_record=False,
                    has_spec_files=False, has_tests_command=False, full_command=FULL)
h.test_result("a green full event with the current command reads passed",
              "full check passed" in "\n".join(lines) and "NOT TESTED" not in "\n".join(lines), "\n".join(lines))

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
