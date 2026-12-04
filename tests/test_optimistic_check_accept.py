#!/usr/bin/env python3
"""optimistic-check.py: decide_accept, fail-closed accept, accepted records, start refusals, read_serial_only."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="optimistic-accept-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")

from _test_harness import Harness  # noqa: E402

SCRIPT = ROOT / "scripts" / "optimistic-check.py"
spec = importlib.util.spec_from_file_location("optimistic_check", SCRIPT)
oc = importlib.util.module_from_spec(spec)
sys.modules["optimistic_check"] = oc
spec.loader.exec_module(oc)

h = Harness("Optimistic check accept")

# ---- T1: decide_accept ----
STATE = {"version": 1, "status": "running", "ticket_worktree": "/t", "main_worktree": "/m",
         "pinned_worktree": "/p", "head": "h" * 40, "tree": "tree1", "digest": "dig1",
         "command": "true", "timeout_secs": 60, "pgid": 1, "pid_start": "x", "started_at": 1.0}
GOOD = {"exit_code": 0, "install_exit": 0, "install_secs": 0.1, "check_secs": 0.2, "timed_out": False}


def decide(state=STATE, result=GOOD, live=False, tree="tree1", digest="dig1", clean=True):
    return oc.decide_accept(state, result, live, tree, digest, clean)


def expect(name, v, verdict, reason):
    h.test_result(name, v.verdict == verdict and v.reason == reason, "got %r" % (tuple(v),))


expect("decide: all conditions hold is accepted/passed", decide(), "accepted", "passed")
expect("decide: install_exit 5 is accepted", decide(result=dict(GOOD, install_exit=5)), "accepted", "passed")
expect("decide: no state", decide(state=None), "no-record", "no-state")
expect("decide: tree differs", decide(tree="other"), "no-record", "tree-differs")
expect("decide: tree None", decide(tree=None), "no-record", "tree-differs")
expect("decide: digest differs", decide(digest="other"), "no-record", "digest-differs")
expect("decide: digest None", decide(digest=None), "no-record", "digest-differs")
expect("decide: dirty worktree", decide(clean=False), "no-record", "dirty")
expect("decide: no result and not live", decide(result=None), "no-record", "no-result")
for code in (1, 4):
    expect("decide: install_exit %d" % code, decide(result=dict(GOOD, install_exit=code)),
           "no-record", "install-failed")
expect("decide: timed out", decide(result=dict(GOOD, timed_out=True)), "no-record", "timed-out")
expect("decide: exit_code 1", decide(result=dict(GOOD, exit_code=1)), "no-record", "failed")
expect("decide: exit_code None", decide(result=dict(GOOD, exit_code=None)), "no-record", "failed")
h.test_result("decide: live run with equal tree and digest and no result is running",
              decide(result=None, live=True).verdict == "running")

# ---- T10: read_serial_only ----
def serial(text):
    wt = Path(tempfile.mkdtemp(dir=TMP))
    if text is not None:
        (wt / "tests").mkdir()
        (wt / "tests" / "run_all.py").write_text(text)
    return oc.read_serial_only(wt)


h.test_result("serial: frozenset literal", serial('SERIAL_ONLY = frozenset({"a.py", "b.py"})\n') == {"a.py", "b.py"})
h.test_result("serial: set literal", serial('SERIAL_ONLY = {"a.py", "b.py"}\n') == {"a.py", "b.py"})
h.test_result("serial: list literal", serial('SERIAL_ONLY = ["a.py", "b.py"]\n') == {"a.py", "b.py"})
h.test_result("serial: missing file is empty", len(serial(None)) == 0)
h.test_result("serial: missing name is empty", len(serial('OTHER = {"a.py"}\n')) == 0)
h.test_result("serial: non-literal value is empty", len(serial('SERIAL_ONLY = compute()\n')) == 0)


# ---- end-to-end fixtures ----
def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


def cli(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=180)


class Fixture:
    def __init__(self, name, with_command=True):
        self.root = TMP / name
        self.main = self.root / "main"
        self.ticket = self.root / "ticket"
        self.scratch = self.root / "scratch"
        self.scratch.mkdir(parents=True)
        self.main.mkdir()
        git(self.main, "init", "-q", "-b", "main")
        (self.main / ".gitignore").write_text(".claude/\n")
        (self.main / "a.txt").write_text("one\n")
        git(self.main, "add", "-A")
        git(self.main, "commit", "-q", "-m", "init")
        git(self.main, "worktree", "add", "-q", "-b", "ticket", str(self.ticket))
        if with_command:
            (self.main / ".claude").mkdir()
            (self.main / ".claude" / "project.yaml").write_text('commands:\n  check: "true"\n')

    def start(self):
        return cli("start", "--scratch", str(self.scratch), "--worktree", str(self.ticket),
                   "--main-worktree", str(self.main))

    def accept(self):
        r = cli("accept", "--scratch", str(self.scratch))
        try:
            return json.loads(r.stdout)
        except ValueError:
            return {"verdict": "unparseable:" + r.stdout + r.stderr}

    @property
    def opt(self):
        return self.scratch / "optimistic"

    def started_and_finished(self):
        r = self.start()
        if r.returncode != 0:
            return False
        deadline = time.time() + 90
        while time.time() < deadline:
            if (self.opt / "result.json").exists():
                time.sleep(0.5)
                return True
            time.sleep(0.3)
        return False

    def no_exit_files(self):
        return not (self.scratch / "check-exit").exists() and not (self.scratch / "full-check.json").exists()


def fails_closed(name, mutate):
    f = Fixture(name)
    ok = f.started_and_finished()
    mutate(f)
    out = f.accept()
    h.test_result("accept fails closed: " + name,
                  ok and out.get("verdict") == "no-record" and f.no_exit_files(),
                  "started=%r out=%r" % (ok, out))


def _corrupt(f):
    (f.opt / "state.json").write_text("{not json")


def _new_commit(f):
    (f.ticket / "a.txt").write_text("two\n")
    git(f.ticket, "commit", "-q", "-am", "more")


fails_closed("missing state.json", lambda f: (f.opt / "state.json").unlink())
fails_closed("corrupt state.json", _corrupt)
fails_closed("missing result.json for a dead pgid", lambda f: (f.opt / "result.json").unlink())
fails_closed("untracked file in ticket worktree", lambda f: (f.ticket / "new.txt").write_text("x"))
fails_closed("untracked file in pinned worktree", lambda f: (f.opt / "wt" / "new.txt").write_text("x"))
fails_closed("new commit after start", _new_commit)

# ---- T3: accepted verdict ----
f = Fixture("accepted")
ok = f.started_and_finished()
out = f.accept()
head = json.loads((f.opt / "state.json").read_text()).get("head") if (f.opt / "state.json").exists() else None


def read(p):
    return p.read_text().strip() if p.exists() else None


h.test_result("accept: verdict accepted when everything holds", ok and out.get("verdict") == "accepted", repr(out))
h.test_result("accept: check-exit contains 0", read(f.scratch / "check-exit") == "0")
h.test_result("accept: check-sha.txt equals the recorded head",
              head is not None and read(f.scratch / "check-sha.txt") == head)
try:
    full = json.loads((f.scratch / "full-check.json").read_text())
except (OSError, ValueError):
    full = {}
h.test_result("accept: full-check.json has all_passed true and cache optimistic",
              full.get("all_passed") is True and full.get("cache") == "optimistic", repr(full))
h.test_result("start/run/accept leave no .claude/check-records in either worktree",
              not (f.ticket / ".claude" / "check-records").exists()
              and not (f.opt / "wt" / ".claude" / "check-records").exists())

# ---- T4: start refusals ----
def refused(name, f, reason=None):
    r = f.start()
    h.test_result("start refuses: " + name,
                  r.returncode == 3 and "not-started" in r.stdout + r.stderr
                  and not (f.opt / "wt").exists() and not (f.opt / "state.json").exists(),
                  "rc=%d out=%r err=%r" % (r.returncode, r.stdout, r.stderr))


f = Fixture("dirty-untracked")
(f.ticket / "new.txt").write_text("x")
refused("untracked file", f)

f = Fixture("dirty-modified")
(f.ticket / "a.txt").write_text("changed\n")
refused("modified tracked file", f)

refused("no check command resolves", Fixture("no-command", with_command=False))

f = Fixture("no-digest")
stamp_dir = Path(git(f.ticket, "rev-parse", "--absolute-git-dir")) / "claude-helpers"
stamp_dir.mkdir(parents=True, exist_ok=True)
(stamp_dir / "deps-stamp.json").write_text("{corrupt")
refused("toolchain digest unavailable", f)

h.summarize_and_exit()
