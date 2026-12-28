#!/usr/bin/env python3
"""check.collect: which test files the full suite really runs, one run of the command per file."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-collect-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import collection, repoconfig  # noqa: E402

WT = TMP / "wt"
A, B, X, AB, SPACE = ("tests/test_a.py", "tests/sub/test_b.py", "tests/x_test.py", "tests/test_ab.py",
                      "tests/test c.py")
for name in (A, B, X, AB, SPACE):
    (WT / name).parent.mkdir(parents=True, exist_ok=True)
    (WT / name).write_text("pass\n")
(TMP / "x.py").write_text("pass\n")  # exists, but outside the worktree
subprocess.run(["git", "init", "-q", str(WT)], check=True)


def collect(command, files, timeout=None):
    text = 'check:\n  full: "true"\n'
    if command is not None:
        text += "  collect: %s\n" % json.dumps(command)
    return collection.run_collect(repoconfig.parse(text), WT, files, timeout_secs=timeout)


def verdicts(result):
    return {f.path: f.verdict for f in result.files}


def show(result):
    return repr(result)


h = Harness("Flow v3 check.collect")

# ---- T9: no files, no process ----
marker = TMP / "collect-ran"
r = collect("touch %s; true {files}" % marker, [])
h.test_result("T9 no files: nothing runs",
              r.how == "no files" and r.files == () and bool(r.summary) and not marker.exists(), show(r))

# ---- T10: not configured ----
r = collect(None, [A, B])
h.test_result("T10 not configured: every file unknown, not checked",
              r.how == "not configured" and r.command is None and verdicts(r) == {A: "unknown", B: "unknown"}
              and all("check.collect" in f.detail for f in r.files)
              and collection.uncollected_test_files(r) == () and "Not checked" in r.summary, show(r))

# ---- T11 / T16: a runner that globs only top-level test files, from a parsed config ----
TOP_ONLY = 'for f in tests/test_*.py; do [ "$f" -ef {files} ] && exit 0; done; exit 1'
r = collect(TOP_ONLY, [A, B, X])
h.test_result("T11 only the top-level test_ file is collected",
              r.how == "check.collect" and verdicts(r) == {A: "collected", B: "uncollected", X: "uncollected"}
              and all("exited 1" in f.detail for f in r.files if f.verdict == "uncollected"), show(r))
h.test_result("T11 uncollected files are listed and named in the summary with the command",
              collection.uncollected_test_files(r) == (B, X) and B in r.summary and X in r.summary
              and TOP_ONLY in r.summary, show(r))

# ---- T12: timeout kills the whole process group ----
pidfile = TMP / "child.pid"
started = time.monotonic()
r = collect("sleep 30 & echo $! > %s; wait; true {files}" % pidfile, [A], timeout=1)
took = time.monotonic() - started


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


child = int(pidfile.read_text()) if pidfile.exists() else 0
for _ in range(50):
    if not child or not alive(child):
        break
    time.sleep(0.1)
h.test_result("T12 a timeout is unknown, quick, and leaves no child",
              verdicts(r) == {A: "unknown"} and "timed out" in r.files[0].detail and took < 10
              and bool(child) and not alive(child), "%.1fs %s" % (took, show(r)))

# ---- T13: which exits are an answer ----
# (command, expected verdict, text the detail must contain, lower-cased)
EXITS = (
    ("no-such-program-flow3 {files}", "unknown", ""),
    ("true {files}; exit 126", "unknown", ""),
    ("true {files}; exit 137", "unknown", "sig"),
    ("true {files}; exit 143", "unknown", "sig"),
    ("sh -c 'kill -9 $$' x {files}; exit $?", "unknown", ""),
    ("true {files}; kill -9 $$", "unknown", ""),
    ("true {files}; exit 1", "uncollected", "1"),
    ("true {files}; exit 5", "uncollected", "5"),
    ("true {files}; exit 125", "uncollected", "125"),
    ("true {files}; exit 128", "uncollected", "128"),
)
for command, verdict, needle in EXITS:
    r = collect(command, [A])
    h.test_result("T13 %s is %s" % (command, verdict),
                  verdicts(r) == {A: verdict} and needle in r.files[0].detail.lower()
                  and collection.uncollected_test_files(r) == ((A,) if verdict == "uncollected" else ()), show(r))

# ---- T14: path normalisation, bad paths, ordering ----
r = collect("true {files}", ["zz/missing.py", "./" + A, str(WT / A), "../x.py", A])
paths = [f.path for f in r.files]
h.test_result("T14 duplicates merge, results sort, only the real in-tree file is judged",
              paths == sorted(paths) and len(paths) == 4
              and verdicts(r) == {p: ("collected" if p == A else "unknown") for p in paths}
              and {A, "zz/missing.py", "../x.py"} <= set(paths), show(r))

# ---- T15: one run per file, one argument per path ----
r = collect(r"case {files} in */test_ab.py|*/test\ c.py) exit 0;; *) exit 1;; esac", [A, AB, SPACE])
h.test_result("T15 each file is judged by its own run, spaces included",
              verdicts(r) == {A: "uncollected", AB: "collected", SPACE: "collected"}, show(r))

# ---- T17: an unknown file is not reported as run ----
r = collect("true {files}", [A, "tests/test_gone.py"])
gone = [f for f in r.files if f.verdict == "unknown"]
h.test_result("T17 summary names the unknown file and reason, and does not claim all files run",
              verdicts(r) == {A: "collected", "tests/test_gone.py": "unknown"} and bool(gone[0].detail)
              and "tests/test_gone.py" in r.summary and gone[0].detail in r.summary
              and not re.search(r"\ball\b", r.summary.lower()), show(r))

# ---- T18: a background child that keeps the output open does not change a clean exit ----
started = time.monotonic()
r = collect("sleep 5 & true {files}", [A], timeout=2)
took = time.monotonic() - started
h.test_result("T18 a background child holding the output does not make a clean exit unknown, and is not waited for",
              verdicts(r) == {A: "collected"} and took < 2, "%.1fs %s" % (took, show(r)))

# ---- T18b: a background child left running after a clean exit is killed ----
bg_pidfile = TMP / "bg-child.pid"
r = collect("sleep 30 & echo $! > %s; true {files}" % shlex.quote(str(bg_pidfile)), [A])
bg_child = int(bg_pidfile.read_text()) if bg_pidfile.exists() and bg_pidfile.read_text().strip() else 0
gone = False
for _ in range(20):
    if not bg_child:
        break
    try:
        os.kill(bg_child, 0)
    except ProcessLookupError:
        gone = True
        break
    time.sleep(0.1)
h.test_result("T18b a background child left by a clean exit is killed",
              verdicts(r) == {A: "collected"} and bool(bg_child) and gone, "child=%s %s" % (bg_child, show(r)))

# ---- T19: an interrupt during the wait kills the command's process group and propagates ----
irq_pidfile = TMP / "irq-child.pid"
real_wait = subprocess.Popen.wait
interrupted = []


def interrupt_once(self, timeout=None):
    if not interrupted:
        interrupted.append(1)
        for _ in range(50):
            if irq_pidfile.exists() and irq_pidfile.read_text().strip():
                break
            time.sleep(0.1)
        raise KeyboardInterrupt
    return real_wait(self, timeout=timeout)


raised = False
try:
    with mock.patch.object(subprocess.Popen, "wait", interrupt_once):
        collect("echo $$ > %s; sleep 30; true {files}" % irq_pidfile, [A])
except KeyboardInterrupt:
    raised = True
irq_child = int(irq_pidfile.read_text()) if irq_pidfile.exists() and irq_pidfile.read_text().strip() else 0
h.test_result("T19 an interrupt propagates, and the command's group is dead",
              raised and bool(irq_child) and not alive(irq_child), "raised=%s child=%s" % (raised, irq_child))

# ---- T20: a descendant that left the group and holds the output does not hold up a timeout ----
helper = TMP / "descend.py"
helper.write_text("import subprocess, sys, time\n"
                  "p = subprocess.Popen(['sleep', '60'], start_new_session=True)\n"
                  "open(sys.argv[1], 'w').write(str(p.pid))\n"
                  "time.sleep(60)\n")
desc_pidfile = TMP / "desc.pid"
started = time.monotonic()
try:
    r = collect("%s %s %s; true {files}" % (shlex.quote(sys.executable), shlex.quote(str(helper)),
                                            shlex.quote(str(desc_pidfile))), [A], timeout=1)
finally:
    took_desc = time.monotonic() - started
    desc = int(desc_pidfile.read_text()) if desc_pidfile.exists() and desc_pidfile.read_text().strip() else 0
    if desc:  # clean up the descendant that the group kill cannot reach
        with contextlib.suppress(ProcessLookupError):
            os.kill(desc, signal.SIGKILL)
h.test_result("T20 a timeout returns unknown promptly even when a session-leaving descendant holds the output",
              verdicts(r) == {A: "unknown"} and "timed out" in r.files[0].detail and took_desc < 10 and bool(desc),
              "%.1fs %s" % (took_desc, show(r)))

# ---- T21: the default timeout comes from check.timeout_secs ----
cfg = repoconfig.parse('check:\n  full: "true"\n  timeout_secs: 1\n  collect: "sleep 5; true {files}"\n')
started = time.monotonic()
r = collection.run_collect(cfg, WT, [A])
took = time.monotonic() - started
h.test_result("T21 with no timeout argument, check.timeout_secs bounds the run",
              verdicts(r) == {A: "unknown"} and "timed out after 1s" in r.files[0].detail and took < 4, show(r))

# ---- T22: a broken check.collect shows its error in the summary ----
r = collect("echo boom; true {files}; exit 2", [A])
h.test_result("T22 an error in check.collect shows its exit code and output in the summary",
              "exited 2" in r.summary and "boom" in r.summary, show(r))

# ---- T23: a file name holding {names} and ';' is quoted, not run ----
QUOTE = "tests/test_{names};touch marker;.py"
(WT / QUOTE).write_text("pass\n")
r = collect("true {files}", [QUOTE])
h.test_result("T23 a file name holding {names} and ';' is judged, and its command is not run",
              verdicts(r) == {QUOTE: "collected"} and not (WT / "marker").exists(), show(r))
filled = repoconfig.fill_tests_command("true {files}", WT, [QUOTE])
h.test_result("T23 the filled command splits into exactly the absolute path",
              shlex.split(filled) == ["true", str(WT / QUOTE)], filled)

h.summarize_and_exit()
