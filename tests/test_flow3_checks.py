#!/usr/bin/env python3
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
# Drop any ambient check-queue setting (a machine-wide CLAUDE_CHECK_MAX_CONCURRENT, or the turn a
# merge gate holds): these tests assume no limit unless they set one themselves.
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
# An unset limit now means 1 (#605); this suite wants no queueing, so say so.
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

from _test_harness import Harness  # noqa: E402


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

res = checks.run("echo $FLOW3_X", clone, "fast", 30, TMP / "logs" / "env.log", env={"FLOW3_X": "seen"})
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
    files = sorted(agents_a.glob("*.json"))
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

h.summarize_and_exit()
