#!/usr/bin/env python3
"""A check run in one worktree reports only that worktree's suites, and says which checkout it ran in."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import re
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="run-all-isolation-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
# Drop any ambient check-queue setting (including a held turn), then turn the queue off.
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import checks  # noqa: E402

PY = shlex.quote(sys.executable)
RUN_ALL = "%s tests/run_all.py" % PY
CHECK_QUEUE = ROOT / "scripts" / "check-queue.py"
RUN_TIMEOUT = 120

# A worktree-only suite that meets the other worktree's suite, so the two runs must overlap.
BARRIER_SUITE = """\
import sys, time
from pathlib import Path
meet = Path({meet!r})
(meet / "ready-{me}").touch()
deadline = time.monotonic() + 45
while not ((meet / "ready-a").exists() and (meet / "ready-b").exists()):
    if time.monotonic() > deadline:
        sys.exit("the other run never arrived")
    time.sleep(0.05)
"""

# A worktree-only suite that records when it starts and ends, to show whether runs overlapped.
TIMED_SUITE = """\
import time
from pathlib import Path
def note(text):
    with open(str(Path({meet!r}) / "order.log"), "a") as f:
        f.write(text + "\\n")
note("start {me}")
time.sleep(1.5)
note("end {me}")
"""


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def make_pair(name, suite=BARRIER_SUITE):
    """A repo with run_all.py and one shared suite, worktree A, and worktree B nested inside A.
    Returns (a, b, meet), where meet is the directory the worktree-only suites share."""
    base = TMP / name
    repo, a, meet = base / "repo", base / "wt-a", base / "meet"
    b = a / ".claude" / "worktrees" / "wt-b"
    (repo / "tests").mkdir(parents=True)
    meet.mkdir()
    shutil.copy(str(ROOT / "tests" / "run_all.py"), str(repo / "tests" / "run_all.py"))
    shutil.copy(str(ROOT / "tests" / "_tempdirs.py"), str(repo / "tests" / "_tempdirs.py"))  # run_all imports it
    (repo / "tests" / "test_shared.py").write_text("print('shared ok')\n")
    git(base, "init", "-q", "-b", "main", str(repo))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    git(repo, "worktree", "add", "-q", "-b", "a", str(a))
    git(repo, "worktree", "add", "-q", "-b", "b", str(b))
    for me, wt in (("a", a), ("b", b)):
        (wt / "tests" / ("test_only_%s.py" % me)).write_text(suite.format(meet=str(meet), me=me))
    return a, b, meet


def run_both(a, b, command, prefix):
    """Run `command` in both worktrees at once, each to its own file. Returns [(rc, output), ...]."""
    paths = [TMP / (prefix + "-a.out"), TMP / (prefix + "-b.out")]
    procs = []
    try:
        for wt, path in zip((a, b), paths):
            with open(str(path), "wb") as sink:
                procs.append(subprocess.Popen(command, cwd=str(wt), stdin=subprocess.DEVNULL,
                                              stdout=sink, stderr=subprocess.STDOUT))
        codes = [p.wait(timeout=RUN_TIMEOUT) for p in procs]
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
    return [(rc, path.read_text(errors="replace")) for rc, path in zip(codes, paths)]


def only_own(output, me):
    other = "b" if me == "a" else "a"
    return "test_only_%s.py" % me in output and "test_only_%s.py" % other not in output


def checkout_lines(output):
    return [line for line in output.splitlines() if line.startswith("Checkout:")]


def names_root(line, root):
    """True when the line names exactly this root, not merely a path underneath it."""
    return re.search(re.escape(str(root)) + r"(?![\w/-])", line) is not None


def all_name(output, own, other):
    lines = checkout_lines(output)
    return bool(lines) and all(names_root(ln, own) and not names_root(ln, other) for ln in lines)


h = Harness("run_all worktree isolation")

# T1: two overlapping direct runs
a, b, _ = make_pair("t1")
results = run_both(a, b, [sys.executable, "tests/run_all.py"], "t1")
for me, own, other, (rc, out) in zip("ab", (a, b), (b, a), results):
    h.test_result("T1 %s: run passes while overlapping the other" % me, rc == 0, out[-2000:])
    h.test_result("T1 %s: reports only its own suites" % me, only_own(out, me), out[-2000:])
    h.test_result("T1 %s: Checkout line names its own worktree root" % me, all_name(out, own, other),
                  repr(checkout_lines(out)))

# T2: through the check queue, two slots (overlapping) and one slot (one after the other)


def queued(limit):
    return [sys.executable, str(CHECK_QUEUE), "run", "--max", str(limit), "--",
            sys.executable, "tests/run_all.py"]


a, b, _ = make_pair("t2-two")
for me, (rc, out) in zip("ab", run_both(a, b, queued(2), "t2-two")):
    h.test_result("T2 max 2 %s: overlapping run passes" % me, rc == 0, out[-2000:])
    h.test_result("T2 max 2 %s: reports only its own suites" % me, only_own(out, me), out[-2000:])

a, b, meet = make_pair("t2-one", TIMED_SUITE)
for me, (rc, out) in zip("ab", run_both(a, b, queued(1), "t2-one")):
    h.test_result("T2 max 1 %s: run passes" % me, rc == 0, out[-2000:])
    h.test_result("T2 max 1 %s: reports only its own suites" % me, only_own(out, me), out[-2000:])
order_log = meet / "order.log"
order = order_log.read_text().splitlines() if order_log.exists() else []
h.test_result("T2 max 1: the runs happen one after the other",
              order in (["start a", "end a", "start b", "end b"], ["start b", "end b", "start a", "end a"]),
              repr(order))

# T3: flow3 checks.run from two threads
a, b, _ = make_pair("t3")
with ThreadPoolExecutor(max_workers=2) as pool:
    futures = [pool.submit(checks.run, RUN_ALL, wt, "full", RUN_TIMEOUT, TMP / "logs" / ("t3-%s.log" % me))
               for me, wt in (("a", a), ("b", b))]
    runs = [f.result() for f in futures]
for me, res in zip("ab", runs):
    out = Path(res.output_path).read_text(errors="replace")
    h.test_result("T3 %s: check passes" % me, res.ok, out[-2000:])
    h.test_result("T3 %s: output file names only its own suite" % me, only_own(out, me), out[-2000:])
    h.test_result("T3 %s: trimmed text names only its own suite" % me, only_own(res.trimmed, me),
                  res.trimmed[-2000:])

# T4: the incident, in sequence: B's run overwrites the shared file A's reader is about to open
a, b, meet = make_pair("t4", "print('ok')\n")
shared = TMP / "t4-shared.out"
for wt in (a, b):
    subprocess.run("%s > %s" % (RUN_ALL, shlex.quote(str(shared))), shell=True, cwd=str(wt),
                   stdin=subprocess.DEVNULL, timeout=RUN_TIMEOUT)
out = shared.read_text(errors="replace")
h.test_result("T4: every Checkout line names B's root, not A's", all_name(out, b, a),
              repr(checkout_lines(out)))
h.test_result("T4: the shared file names test_only_b.py", "test_only_b.py" in out, out[-2000:])

shutil.rmtree(str(TMP), ignore_errors=True)
h.summarize_and_exit()
