#!/usr/bin/env python3
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
# Drop any ambient check-queue setting (a machine-wide CLAUDE_CHECK_MAX_CONCURRENT, or the turn a
# merge gate holds): these tests assume no limit unless they set one themselves.
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
# An unset limit now means 1 (#605); this suite wants no queueing, so say so.
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, files=None):
    """A bare origin plus a clone with main pushed. Returns (clone, origin)."""
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    for rel, text in (files or {"README.md": "hi\n"}).items():
        p = clone / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    return clone, origin


def commit_push(clone, rel, text, msg, branch="main"):
    p = clone / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", msg], clone)
    sh(["git", "push", "-q", "origin", "HEAD:" + branch], clone)
    return sh(["git", "rev-parse", "HEAD"], clone)

import time  # noqa: E402

from scripts.flow3 import checks, gitops  # noqa: E402

h = Harness("Flow v3 checks")
clone, _ = make_repo("c1")
out = TMP / "logs" / "nested" / "ok.log"

res = checks.run("echo hello; echo oops 1>&2", clone, "fast", 30, out)
h.test_result("pass: ok, exit 0", res.ok and res.exit_code == 0 and not res.timed_out and not res.reused)
h.test_result("output file written (stdout and stderr, parent dirs created)",
              out.exists() and "hello" in out.read_text() and "oops" in out.read_text())
h.test_result("CheckRun fields", res.mode == "fast" and res.command.startswith("echo")
              and res.output_path == str(out) and res.duration_secs >= 0 and "hello" in res.trimmed)
h.test_result("tree taken from the repo", res.tree == gitops.tree_id(clone), res.tree)

res = checks.run("echo broken; exit 3", clone, "full", 30, TMP / "logs" / "fail.log")
h.test_result("fail: not ok, exit code kept", (not res.ok) and res.exit_code == 3 and not res.timed_out)

nogit = TMP / "plain"
nogit.mkdir()
res = checks.run("true", nogit, "install", 30, TMP / "logs" / "plain.log")
h.test_result("tree is empty outside a git repo", res.ok and res.tree == "")

res = checks.run("echo $FLOW3_X", clone, "fast", 30, TMP / "logs" / "env.log", env={"FLOW3_X": "seen"})  # keeps-home: checks.run merges this over os.environ
h.test_result("env is passed through", "seen" in res.trimmed)

marker = TMP / "child.pid"
t0 = time.monotonic()
res = checks.run("sleep 30 & echo $! > %s; wait" % marker, clone, "fast", 1, TMP / "logs" / "to.log")
h.test_result("timeout: timed_out, not ok, quick", res.timed_out and not res.ok and time.monotonic() - t0 < 10,
              "%.1fs" % (time.monotonic() - t0))
time.sleep(0.3)
pid = int(marker.read_text().strip())
try:
    os.kill(pid, 0)
    alive = True
except ProcessLookupError:
    alive = False
h.test_result("timeout: the child process group is gone", not alive)

# trim
big = "\n".join("line %d ok" % i for i in range(2000))
lines = big.split("\n")
lines[700] = "FAIL tests/test_x.py::test_important - AssertionError"
lines[1200] = "Traceback (most recent call last):"
text = "\n".join(lines)
trimmed = checks.trim(text, 3000)
h.test_result("trim keeps the earlier failure line", "FAIL tests/test_x.py::test_important" in trimmed)
h.test_result("trim keeps the traceback line", "Traceback (most recent call last):" in trimmed)
h.test_result("trim keeps the last line", "line 1999 ok" in trimmed)
h.test_result("trim stays within budget and says it cut", len(trimmed) < 3600 and "cut" in trimmed, str(len(trimmed)))
h.test_result("trim drops boring middle lines", "line 300 ok" not in trimmed)
h.test_result("trim leaves short output alone", checks.trim("short\n") == "short\n")
h.test_result("trim caps very long lines", len(checks.trim("x" * 20000 + "\nFAIL\n", 1000)) < 1500)

# trim on a test runner's output: colour codes go, and the failed test's block beats console noise
noise = []
for i in range(400):
    noise += ["\x1b[32m(pass)\x1b[0m suite > case %d" % i, "error: a mock rejected the request", "    at mock.ts:%d" % i]
block = ["  expect(calls).toHaveLength(1)", "error: expect(received).toHaveLength(expected)", "Expected length: 1",
         "Received length: 0", "\x1b[31m\u2717\x1b[0m suite > T1: emits once [4.02ms]"]
out = checks.trim("\n".join(noise[:600] + block + noise[600:]) + "\n", 3000)
h.test_result("trim removes colour codes", "\x1b" not in out)
h.test_result("trim keeps the failed test's own block when passing tests print errors too",
              "T1: emits once" in out and "Expected length: 1" in out and "Received length: 0" in out, out[:300])
h.test_result("trim says the kept lines are failure blocks", "lines from failure blocks" in out.splitlines()[0], out.splitlines()[0])
h.test_result("strip_ansi leaves plain text alone", checks.strip_ansi("a \x1b[1;31mb\x1b[0m c") == "a b c")
h.test_result("strip_ansi removes an OSC sequence terminated by the string terminator (ESC backslash)",
              checks.strip_ansi("\x1b]0;window title\x1b\\hello") == "hello"
              and checks.strip_ansi("a\x1b]8;;http://example.invalid\x1b\\b") == "ab")
h.test_result("strip_ansi removes an OSC sequence terminated by BEL",
              checks.strip_ansi("\x1b]0;window title\x07hello") == "hello")

# trim with the default budget: a long output is shortened, keeps the failure and the tail
long_lines = ["line %d ok" % i for i in range(3000)]
long_lines[1500] = "FAIL tests/test_y.py::test_late - AssertionError"
long_text = "\n".join(long_lines)
t_default = checks.trim(long_text)
h.test_result("trim with the default budget shortens a long output, keeps the failure line and the last line",
              isinstance(t_default, str) and len(t_default) < len(long_text)
              and len(t_default) <= 12000 + 500
              and "FAIL tests/test_y.py::test_late" in t_default and "line 2999 ok" in t_default,
              str(len(t_default)))

# record_pass / passed_before
h.test_result("nothing recorded yet", not checks.passed_before("r", "tree1", "just check"))
checks.record_pass("r", "tree1", "just check")
h.test_result("recorded pass is found", checks.passed_before("r", "tree1", "just check"))
h.test_result("keyed by tree", not checks.passed_before("r", "tree2", "just check"))
h.test_result("keyed by command", not checks.passed_before("r", "tree1", "just check-minimum"))
h.test_result("keyed by repo", not checks.passed_before("other", "tree1", "just check"))
checks.record_pass("r", "tree2", "just check")
h.test_result("records accumulate", checks.passed_before("r", "tree1", "just check")
              and checks.passed_before("r", "tree2", "just check"))
checks.record_pass("r", "", "x")
h.test_result("an empty tree is never recorded", not checks.passed_before("r", "", "x"))

# satisfying_commands: a full pass also satisfies fast, never the reverse (#983)
for mode, command, fast, full, want in [
        ("fast", "f", "f", "F", ["f", "F"]),
        ("full", "F", "f", "F", ["F"]),
        ("fast", "f", "f", "f", ["f"]),
        ("fast", "f", "f", "", ["f"]),
        ("full", "f", "f", "f", ["f"]),
        ("fast", "other", "f", "F", ["other"]),
        ("tests", "t", "f", "F", ["t"]),
        ("install", "i", "f", "F", ["i"]),
]:
    got = checks.satisfying_commands(mode, command, fast, full)
    h.test_result("satisfying_commands(%s, %r, fast=%r, full=%r) is %r" % (mode, command, fast, full, want),
                  got == want, repr(got))

# pass_on_record: the first command with a recorded pass on the tree
checks.record_pass("r", "tree3", "full")
h.test_result("pass_on_record: the stronger command's pass is found",
              checks.pass_on_record("r", "tree3", ["fast", "full"]) == "full")
checks.record_pass("r", "tree3", "fast")
h.test_result("pass_on_record: the check's own command comes first",
              checks.pass_on_record("r", "tree3", ["fast", "full"]) == "fast")
h.test_result("pass_on_record: nothing recorded is None",
              checks.pass_on_record("r", "tree4", ["fast", "full"]) is None)
h.test_result("pass_on_record: an empty tree is None", checks.pass_on_record("r", "", ["x"]) is None)

# check queue (check.max_concurrent): the turn is taken before the clock starts, the held env reaches the
# child, and install and format are never queued
from contextlib import contextmanager  # noqa: E402

from scripts.workflow import check_queue  # noqa: E402

calls = []
yielded_at = []


@contextmanager
def fake_slot(cwd, label="", limit=None, on_wait=None, priority=check_queue.PRIORITY_NORMAL, **kwargs):
    calls.append(label)
    time.sleep(1.5)  # a wait longer than the timeout below
    yielded_at.append(time.monotonic())
    yield {check_queue.HELD_ENV: "k1"}


real_slot = check_queue.slot
check_queue.slot = fake_slot
try:
    qres = checks.run('echo "held=$%s"' % check_queue.HELD_ENV, clone, "fast", 1, TMP / "logs" / "q.log")
    since_turn = time.monotonic() - yielded_at[-1]
    h.test_result("queue wait counts toward neither the timeout nor the duration",
                  qres.ok and not qres.timed_out and qres.duration_secs <= since_turn,
                  "duration %s, since the turn %s" % (qres.duration_secs, since_turn))
    h.test_result("the held environment reaches the child", "held=k1" in qres.trimmed, qres.trimmed)
    calls.clear()
    checks.run("true", clone, "install", 30, TMP / "logs" / "qi.log")
    checks.run("true", clone, "format", 30, TMP / "logs" / "qf.log")
    h.test_result("install and format are not queued", calls == [], str(calls))
    for m in ("fast", "full", "tests"):
        checks.run("true", clone, m, 30, TMP / "logs" / ("q%s.log" % m))
    h.test_result("fast, full and tests are queued", calls == ["fast", "full", "tests"], str(calls))
    lanes = []

    @contextmanager
    def lane_slot(cwd, label="", limit=None, on_wait=None, priority=check_queue.PRIORITY_NORMAL,
                  lane=check_queue.LANE_MAIN, **kwargs):
        lanes.append((label, lane))
        yield {}

    check_queue.slot = lane_slot
    for m, cmd in (("fast", "true"), ("fast", "true || pytest -q"), ("full", "true"), ("tests", "true")):
        r = checks.run(cmd, clone, m, 30, TMP / "logs" / "lane.log")
        h.test_result("checks.run %s `%s` records the lane it queued in" % (m, cmd), r.lane == lanes[-1][1],
                      "%s vs %s" % (r.lane, lanes))
    h.test_result("a static fast check and a spec-test run queue in the short lane, a fast check that runs a "
                  "test suite and the full check in the main lane",
                  lanes == [("fast", "short"), ("fast", "main"), ("full", "main"), ("tests", "short")], str(lanes))
finally:
    check_queue.slot = real_slot
nres = checks.run('echo "held=${%s:-none}"' % check_queue.HELD_ENV, clone, "fast", 30, TMP / "logs" / "n.log")
h.test_result("with no limit the environment is unchanged", "held=none" in nres.trimmed, nres.trimmed)

# agents_dir: a running check is recorded while it runs and forgotten when it ends
import json  # noqa: E402
import threading  # noqa: E402

agents_a = TMP / "agents-a"
agents_a.mkdir()
release = TMP / "release.flag"
box = {}


def _run_waiting():
    box["res"] = checks.run("while [ ! -f %s ]; do sleep 0.1; done" % release, clone, "tests", 30,
                            TMP / "logs" / "rec.log", agents_dir=agents_a)


worker = threading.Thread(target=_run_waiting)
worker.start()
seen = None
deadline = time.monotonic() + 10
while time.monotonic() < deadline:
    files = sorted(f for f in agents_a.glob("*.json") if not f.name.startswith("pending-"))
    if files:
        seen = files
        break
    time.sleep(0.05)
rec_ok = False
if seen and len(seen) == 1:
    rec_data = json.loads(seen[0].read_text())
    rec_ok = rec_data.get("role") == "tests" and seen[0].name == "%d.json" % rec_data.get("pid")
h.test_result("while the check runs, agents_dir holds one record for its pid with the mode as role",
              rec_ok, str(seen))
pending_deadline = time.monotonic() + 5
while list(agents_a.glob("pending-*.json")) and time.monotonic() < pending_deadline:
    time.sleep(0.05)
h.test_result("once recorded, the check's placeholder is gone", list(agents_a.glob("pending-*.json")) == [],
              str(list(agents_a.iterdir())))
release.write_text("go")
worker.join(30)
h.test_result("check finishes ok once released", not worker.is_alive() and box.get("res") is not None
              and box["res"].ok, str(box.get("res")))
h.test_result("after the check ends, agents_dir is empty", list(agents_a.glob("*.json")) == [],
              str(list(agents_a.glob("*.json"))))

# agents_dir: when the wait raises, the still-running group is killed and its record removed
agents_b = TMP / "agents-b"
agents_b.mkdir()
captured = {}


@contextmanager
def fake_slot_held(cwd, label="", limit=None, on_wait=None, priority=check_queue.PRIORITY_NORMAL, **kwargs):
    yield {check_queue.HELD_ENV: "k2"}


def raising_attach_child(held, pid):
    captured["pid"] = pid
    captured["records"] = sorted(agents_b.glob("*.json"))
    raise RuntimeError("wait failed")


real_attach = check_queue.attach_child
check_queue.slot = fake_slot_held
check_queue.attach_child = raising_attach_child
raised = False
try:
    checks.run("sleep 30", clone, "fast", 30, TMP / "logs" / "raise.log", agents_dir=agents_b)
except RuntimeError:
    raised = True
finally:
    check_queue.slot = real_slot
    check_queue.attach_child = real_attach
h.test_result("the wait's error reaches the caller", raised)
h.test_result("while the wait ran, the record existed", len(captured.get("records", [])) == 1,
              str(captured.get("records")))
time.sleep(0.3)
try:
    os.kill(captured.get("pid", 0), 0)
    still = True
except (ProcessLookupError, ValueError):
    still = False
h.test_result("when the wait raises, the running group is killed", not still)
h.test_result("when the wait raises, the record is removed", list(agents_b.glob("*.json")) == [])

# missing_dependency: a tool's own "cannot find it" line counts; the same words in a test title do not (#625)
MISSING_DEP_CASES = [
    ("python traceback", "ModuleNotFoundError: No module named 'yaml'", True),
    ("pytest detail line", "E   ModuleNotFoundError: No module named 'yaml'", True),
    ("python -m", "/usr/bin/python3: No module named mypy", True),
    ("old ImportError", "ImportError: No module named requests", True),
    ("bash", "bash: line 1: ruff: command not found", True),
    ("sh", "sh: shellcheck: command not found", True),
    ("zsh", "zsh: command not found: just", True),
    ("node require", "Error: Cannot find module 'left-pad'", True),
    ("node import", "Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'vite' imported from /x/y.js", True),
    ("node_modules gone", "error: node_modules/.bin/tsc: No such file or directory", True),
    ("coloured line", "\x1b[31mbash: ruff: command not found\x1b[0m", True),
    ("passing test title, command", "✓ infra marker alone (command not found): class is 'infra'", False),
    ("passing test title, module", "✓ a log with ModuleNotFoundError: No module named 'x' is INCONCLUSIVE", False),
    ("PASS line", "PASS reports bash: foo: command not found", False),
    ("heading, command", "[Section 9] the words command not found alone give INCONCLUSIVE", False),
    ("heading, module", "[Section 14] 'Cannot find module' pattern gives INCONCLUSIVE", False),
    ("heading, node_modules", "[Section 8] node_modules error pattern gives INCONCLUSIVE", False),
    ("prose", "No module named in the plan is on disk", False),
    ("plain failure", "FAILED tests/x.py::t1 - assert 1 == 2", False),
    ("empty", "", False),
]
bad = [name for name, line, want in MISSING_DEP_CASES
       if checks.missing_dependency("start\n%s\nend\n" % line) is not want]
h.test_result("missing_dependency: tool errors count, test titles and prose do not", not bad, str(bad))
h.test_result("missing_dependency: one real line among passing-test lines still counts",
              checks.missing_dependency("✓ handles command not found\nsh: just: command not found\n"))


# names_its_failures: a red that names a failed test, lint finding or type error skips the confirm re-run (#983)
NAMED_CASES = [
    ("pytest FAILED", "FAILED tests/test_x.py::test_one - assert 1 == 2", True),
    ("repo runner cross mark", "  \u2717 test_flow3_heal.py", True),
    ("harness failed test", "\u2717 check-work: fixer round 1 fixes", True),
    ("unittest", "test_a (tests.T.test_a) ... FAILED", True),
    ("ruff concise", "scripts/x.py:3:8: F401 [*] `os` imported but unused", True),
    ("ruff full location", " --> scripts/x.py:1:8", True),
    ("eslint unix", "/src/a.js:1:10: 'x' is defined but never used. [Error/no-unused-vars]", True),
    ("mypy", "scripts/flow3/x.py:12: error: Incompatible types in assignment", True),
    ("mypy with column", "scripts/flow3/x.py:12:5: error: Name \"y\" is not defined  [name-defined]", True),
    ("tsc", "src/a.ts(3,7): error TS2322: Type 'string' is not assignable to type 'number'.", True),
    ("shellcheck", "     ^-- SC2086 (info): Double quote to prevent globbing and word splitting.", True),
    ("shellcheck gcc", "b.sh:2:6: note: Double quote to prevent globbing. [SC2086]", True),
    ("coloured FAILED", "\x1b[31mFAILED tests/test_x.py::t\x1b[0m", True),
    ("passing test quoting an error", "\u2713 reports error TS2322 and FAILED lines verbatim", False),
    ("PASS line quoting mypy", "PASS a.py:1: error: shown in the fixture", False),
    ("bare traceback", "Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
                       "ValueError: boom", False),
    ("exit with prose", "make: *** [check] Error 2", False),
    ("timestamped log line", "2026-12-10:12:30: started [ok]", False),
    ("empty", "", False),
]
bad = [name for name, text, want in NAMED_CASES if checks.names_its_failures("start\n%s\nend\n" % text) is not want]
h.test_result("names_its_failures: failed tests, lint and type errors count; passes, crashes and prose do not",
              not bad, str(bad))

# should_confirm_red: every setting against a named red, an unnamed red and a timed-out run
NAMED, UNNAMED = "FAILED tests/test_x.py::t\n", "Traceback (most recent call last):\nValueError\n"
CONFIRM_CASES = [
    (True, NAMED, False, True), (True, UNNAMED, False, True), (True, NAMED, True, True),
    (False, NAMED, False, False), (False, UNNAMED, False, False), (False, NAMED, True, False),
    ("auto", NAMED, False, False), ("auto", UNNAMED, False, True), ("auto", NAMED, True, True),
]
bad = [c for c in CONFIRM_CASES if checks.should_confirm_red(c[0], c[1], c[2]) is not c[3]]
h.test_result("should_confirm_red: true always, false never, auto only for an unnamed or timed-out red",
              not bad, str(bad))

# rerun_after_idle_fixer: a fresh run only for a clean, unchanged, known tree, once per check call
T1, T2 = "a" * 40, "b" * 40
IDLE_CASES = [
    ("unchanged, clean, first time", T1, T1, True, False, True),
    ("unchanged, clean, already re-run", T1, T1, True, True, False),
    ("unchanged, dirty worktree", T1, T1, False, False, False),
    ("fixer moved the tree", T1, T2, True, False, False),
    ("tree now unknown", T1, "", True, False, False),
    ("both trees empty", "", "", True, False, False),
    ("red tree unknown", "", T1, True, False, False),
]
bad = [c[0] for c in IDLE_CASES if checks.rerun_after_idle_fixer(c[1], c[2], c[3], c[4]) is not c[5]]
h.test_result("rerun_after_idle_fixer: true only for a clean, known, unchanged tree not yet re-run", not bad, str(bad))

h.summarize_and_exit()
