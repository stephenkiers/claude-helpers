#!/usr/bin/env python3
"""
suite_scan says whether a green suite's output shows that the ticket's test files ran.

Plain files in a temp dir. No git, no network.
Run with: python3 tests/test_flow3_suite_scan.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
import traceback
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-suite-scan-")).resolve()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import suite_scan  # noqa: E402
from scripts.flow3.types import CheckRun  # noqa: E402

h = Harness("flow3 suite scan")

A = "tests/test_a.py"
B = "tests/test_b.py"
TREE = "a" * 40
CMD = "make test"


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


def log(name: str, text: str) -> str:
    path = TMP / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def run(output_path: str, mode: str = "full", reused: bool = False) -> CheckRun:
    return CheckRun(ok=True, command=CMD, exit_code=0, timed_out=False, output_path=output_path,
                    trimmed="", mode=mode, tree=TREE, reused=reused)


def event(output: str, **over: object) -> dict:
    ev = {"kind": "check", "mode": "full", "ok": True, "exit_code": 0, "timed_out": False,
          "tree": TREE, "output": output, "command": CMD}
    ev.update(over)
    return ev


@case("T10 a named file is seen; a file absent beside other test names is missing")
def _named_and_missing() -> None:
    table = [
        ("path", [A], "tests/test_a.py::test_one PASSED\n", "seen", []),
        ("bare name, as the repo suite prints it", [A], "# test_a.py: 1.0s (exit 0)\n", "seen", []),
        ("ansi codes", [A], "tests/\x1b[1mtest_a.py\x1b[0m \x1b[32mPASSED\x1b[0m\n", "seen", []),
        ("ansi before the path", [A], "\x1b[32mtests/test_a.py\x1b[0m ok\n", "seen", []),
        ("only another file", [A], "tests/test_other.py PASSED\n", "missing", [A]),
        ("same name, other folder", [A], "other/test_a.py PASSED\n", "missing", [A]),
        ("one of two", [A, B], "tests/test_a.py PASSED\n", "missing", [B]),
    ]
    wrong = []
    for label, files, text, state, missing in table:
        got = suite_scan.scan(files, text)
        if (got.state, list(got.missing), list(got.files)) != (state, missing, files):
            wrong.append((label, got))
    assert not wrong, wrong


@case("T10 output with no test names is assumed passed; empty, unreadable or missing output could not be checked")
def _assumed() -> None:
    unreadable = TMP / "a-directory"
    unreadable.mkdir()
    table = [
        ("no names", log("no-names.log", "....\n5 passed in 0.10s\n"), "assumed", "assumed passed"),
        ("empty", log("empty.log", ""), "unchecked", "could not be checked"),
        ("unreadable", str(unreadable), "unchecked", "could not be checked"),
        ("missing", str(TMP / "never-written.log"), "unchecked", "could not be checked"),
        ("no path", "", "unchecked", "could not be checked"),
    ]
    wrong = []
    for label, path, state, words in table:
        got = suite_scan.scan_run([A], run(path), [])
        data = got.data()
        if not (got.state == state and not got.missing
                and words in got.line() and got.tooltip() and got.hint()
                and (data["state"], data["line"], data["tooltip"], data["hint"])
                == (state, got.line(), got.tooltip(), got.hint())):
            wrong.append((label, got))
    assert not wrong, wrong


@case("T10 a file the collect command did not collect is missing, not assumed")
def _uncollected() -> None:
    got = suite_scan.scan_run([A], run(log("quiet.log", "5 passed\n")), [], uncollected=[A])

    assert (got.state, list(got.missing)) == ("missing", [A]), got


@case("T10 a reused run reads the newest green event with the same tree and command")
def _reused() -> None:
    old = log("old.log", "OLD\n")
    new = log("new.log", "NEW\n")
    bad = log("bad.log", "BAD\n")
    reused = run("", mode="fast", reused=True)
    noise = [
        event(bad, ok=False),
        event(bad, tree="b" * 40),
        event(bad, command="make other"),
        {"kind": "check_reused", "mode": "fast", "tree": TREE, "ok": True, "command": CMD},
    ]

    got = suite_scan.output_of(reused, [event(old), event(new)] + noise)
    assert got == new, got
    assert suite_scan.output_of(reused, noise) == ""

    legacy = event(old, mode="full")
    del legacy["command"]
    assert suite_scan.output_of(reused, [legacy]) == ""
    assert suite_scan.output_of(run("", mode="full", reused=True), [legacy]) == old


@case("T10 a same-named file in another folder, or a folder whose name ends with the ticket's, is missing")
def _folder_boundaries() -> None:
    cases = [
        ("tests/test_a.py", "mytests/test_a.py PASSED\ntests/test_other.py PASSED\n", "missing"),
        ("tests/test_a.py", "integration_tests/test_a.py PASSED\ntests/test_other.py PASSED\n", "missing"),
        ("tests/test_a.py", "/test_a.py PASSED\ntests/test_other.py PASSED\n", "missing"),
        ("app/[id]/page.test.tsx", "other/[id]/page.test.tsx PASSED\ntests/test_other.py PASSED\n", "missing"),
        ("app/[id]/page.test.tsx", "tests/test_other.py PASSED\napp/[id]/page.test.tsx PASSED\n", "seen"),
        ("app/[id]/page.test.tsx", "tests/test_other.py PASSED\n/repo/app/[id]/page.test.tsx PASSED\n", "seen"),
        ("test_a.py", "tests/test_other.py PASSED\n/repo/test_a.py PASSED\n", "missing"),
        ("test_a.py", "tests/test_other.py PASSED\ntest_a.py PASSED\n", "seen"),
    ]
    wrong = []
    for path, text, state in cases:
        got = suite_scan.scan([path], text)
        if got.state != state:
            wrong.append((path, text, got))
    assert not wrong, wrong


@case("T10 a file flagged uncollected that the output names is seen")
def _uncollected_but_named() -> None:
    got = suite_scan.scan_run([A], run(log("named.log", "tests/test_a.py PASSED\n")), [], uncollected=[A])
    assert (got.state, list(got.missing)) == ("seen", []), got


@case("T10 a second suite's names after a warnings summary count; names only inside the summary do not")
def _warnings_summary() -> None:
    later = ("tests/test_other.py PASSED\n"
             "=========================== warnings summary ===========================\n"
             "tests/test_other.py::test_w\n"
             "  /x: DeprecationWarning: old\n"
             "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\n"
             "=========================== 1 passed in 0.10s ===========================\n"
             "tests/test_a.py PASSED\n")
    only_in_summary = ("5 passed in 0.10s\n"
                       "=========================== warnings summary ===========================\n"
                       "tests/test_a.py::test_w\n"
                       "  /x: DeprecationWarning: old\n"
                       "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\n")
    got = suite_scan.scan([A], later)
    gone = suite_scan.scan([A], only_in_summary)
    assert got.state == "seen", got
    assert gone.state == "assumed", gone


@case("T10 an assumed scan's hint asks for names only when the output named none")
def _hints() -> None:
    no_names = suite_scan.scan_run([A], run(log("hint-quiet.log", "5 passed\n")), [])
    empty = suite_scan.scan_run([A], run(log("hint-empty.log", "")), [])
    assert "prints the test file names" in no_names.hint(), no_names.hint()
    assert empty.hint() and "prints the test file names" not in empty.hint(), empty.hint()


h.summarize_and_exit()
