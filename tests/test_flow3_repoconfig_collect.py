#!/usr/bin/env python3
"""check.collect, fast_runs_tests, and the doctor's two `WARN tests:` lines about unmeasured tests."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-collect-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ.pop("FLOW3_CONFIG_HOME", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402
from scripts.flow3 import repoconfig  # noqa: E402
from scripts.flow3.repoconfig import ConfigError  # noqa: E402

h = Harness("Flow v3 repoconfig: check.collect and test warnings")
COLLECT = "sh c.sh {files}"
NOT_SET = "WARN tests: check.tests is not set"
# (fast, full, whether fast runs tests)
FAST_CASES = (
    ("pytest -q", "just ci", True),
    ("just ci", "just ci", True),
    ("just check", "just ci", True),
    ("ruff check .", "just ci", False),
    ("just check-minimum", "just ci", False),
    ("tsc --noEmit", "just ci", False),
)


def text(**check):
    """flow.yaml text (JSON is valid YAML)."""
    return json.dumps({"provider": "local", "check": check})


def attempt(name, fn):
    """Record fn() -> (passed, message); an exception is a failure of that one result."""
    try:
        passed, message = fn()
    except Exception as exc:  # noqa: BLE001
        passed, message = False, "%s: %s" % (type(exc).__name__, exc)
    h.test_result(name, passed, message)


def parsed_collect(yaml_text):
    value = repoconfig.parse(yaml_text).check_collect
    return value


def t1():
    got = (parsed_collect(text(full="true", collect=COLLECT)), parsed_collect(text(full="true")))
    return got == (COLLECT, None), repr(got)


attempt("T1 check.collect is parsed, and is None when absent", t1)

for label, bad in (("empty", ""), ("not a string", 3), ("no {files}", "sh c.sh"),
                   ("quoted placeholder", 'sh c.sh "{files}"'), ("names only", "sh c.sh {names}"),
                   ("files and names", "sh c.sh {files} {names}")):
    def t2(bad=bad):
        try:
            repoconfig.parse(text(full="true", collect=bad))
        except ConfigError as exc:
            # An "unknown key" error also names the key; it is not a validation of its value.
            return "check.collect" in str(exc) and "unknown key" not in str(exc), str(exc)
        return False, "no ConfigError"

    attempt("T2 check.collect rejected: " + label, t2)


def t3():
    with_key = repoconfig.render({"check": {"full": "true", "collect": COLLECT}})
    without = repoconfig.render({"check": {"full": "true"}})
    got = (parsed_collect(with_key), parsed_collect(without))
    return got == (COLLECT, None), "%r\n%s" % (got, with_key)


attempt("T3 render round-trips check.collect", t3)

for fast, full, runs in FAST_CASES:
    def t4(fast=fast, full=full, runs=runs):
        got = repoconfig.fast_runs_tests(repoconfig.parse(text(fast=fast, full=full)))
        return got is runs, repr(got)

    attempt("T4 fast_runs_tests(%r, full %r) is %s" % (fast, full, runs), t4)

# doctor: one sandbox repo, with flow.yaml rewritten for each case (no checks are run)
REPO = TMP / "repo"
seeded_repo(TMP, TMP / "origin.git", REPO, {"README.md": "hi\n"}, set_head=True)
(REPO / ".claude").mkdir(exist_ok=True)


def doctor(**check):
    (REPO / ".claude" / "flow.yaml").write_text(text(**check))
    return repoconfig.doctor(REPO)


def no_runs_warnings(rep, fast):
    start = "WARN tests: check.fast `%s` does not look like it runs tests" % fast
    return [x for x in rep.lines if x.startswith(start)]


def t5():
    rep = doctor(full="true")
    return (rep.ok and any(x.startswith(NOT_SET) for x in rep.lines)
            and not any(x.startswith("note check.tests is not set") for x in rep.lines)), "\n".join(rep.lines)


attempt("T5 doctor WARNs, not notes, that check.tests is not set", t5)

TESTS_FORMS = (("one command", "pytest {files}"), ("mapping", {"*.py": "pytest {files}"}))
for label, tests in TESTS_FORMS:
    def t6(tests=tests):
        rep = doctor(full="true", fast="ruff check .", tests=tests)
        return (rep.ok and not any(x.startswith(NOT_SET) for x in rep.lines)
                and not no_runs_warnings(rep, "ruff check .")), "\n".join(rep.lines)

    attempt("T6/T7 no test warnings with check.tests as " + label, t6)

for fast, full, count in (("ruff check .", "true", 1), ("ruff check .", "ruff check .", 0), ("pytest -q", "true", 0)):
    def t7(fast=fast, full=full, count=count):
        rep = doctor(fast=fast, full=full)
        return rep.ok and len(no_runs_warnings(rep, fast)) == count, "\n".join(rep.lines)

    attempt("T7 fast %r, full %r: %d warning(s)" % (fast, full, count), t7)

for fast, full, _ in FAST_CASES:
    def t8(fast=fast, full=full):
        rep = doctor(fast=fast, full=full)
        warned = bool(no_runs_warnings(rep, fast))
        runs = repoconfig.fast_runs_tests(repoconfig.parse(text(fast=fast, full=full)))
        return warned is (not runs), "warned=%s runs=%s" % (warned, runs)

    attempt("T8 warning agrees with fast_runs_tests for %r" % fast, t8)

h.summarize_and_exit()
