#!/usr/bin/env python3
"""optimistic-check.py: cancel, idempotence, pid reuse, restart, contend, and the queue ticket."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="optimistic-cancel-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from _test_harness import Harness  # noqa: E402
from scripts.workflow import check_queue  # noqa: E402

SCRIPT = ROOT / "scripts" / "optimistic-check.py"
h = Harness("Optimistic check cancel")

SLEEPER = "(sleep 300; true)"  # the subshell makes the sleep a grandchild of the runner
FIXTURES = []
STRAYS = []


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


def cli(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=180)


def group_gone(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def wait_for(pred, secs=30):
    deadline = time.time() + secs
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.2)
    return pred()


class Fixture:
    def __init__(self, name, command="true", serial_only=None):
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
        if serial_only is not None:
            (self.ticket / "tests").mkdir()
            (self.ticket / "tests" / "run_all.py").write_text("SERIAL_ONLY = frozenset({%s})\n" % serial_only)
            git(self.ticket, "add", "-A")
            git(self.ticket, "commit", "-q", "-m", "run_all")
        (self.main / ".claude").mkdir()
        (self.main / ".claude" / "project.yaml").write_text('commands:\n  check: "%s"\n' % command)
        FIXTURES.append(self)

    @property
    def opt(self):
        return self.scratch / "optimistic"

    @property
    def wt(self):
        return self.opt / "wt"

    def start(self):
        return cli("start", "--scratch", str(self.scratch), "--worktree", str(self.ticket),
                   "--main-worktree", str(self.main))

    def cancel(self):
        r = cli("cancel", "--scratch", str(self.scratch))
        try:
            out = json.loads(r.stdout)
        except ValueError:
            out = {}
        return r.returncode, out

    def contend(self, *paths):
        r = cli("contend", "--scratch", str(self.scratch), "--worktree", str(self.ticket), "--", *paths)
        return r.stdout.strip()

    def state(self):
        try:
            return json.loads((self.opt / "state.json").read_text())
        except (OSError, ValueError):
            return {}

    def pgid(self):
        return self.state().get("pgid")

    def start_live(self):
        r = self.start()
        ok = r.returncode == 0 and wait_for(lambda: bool(self.pgid()))
        time.sleep(1.5)  # let the subshell and its sleep spawn
        return ok

    def worktree_listed(self):
        return "/optimistic/wt" in git(self.main, "worktree", "list", "--porcelain")

    def clean(self):
        """No pinned directory and no pinned entry in git worktree list."""
        return not self.wt.exists() and not self.worktree_listed()

    def tickets(self):
        entry = check_queue.status(self.ticket).get(check_queue.queue_key(self.ticket), {})
        rows = list(entry.get("running", [])) + list(entry.get("waiting", []))
        return [t for t in rows if t.get("label") == "optimistic-check"]


# ---- T5: cancel kills the whole group, including a grandchild ----
f = Fixture("kill-group", SLEEPER)
started = f.start_live()
pgid = f.pgid()
wt_before = f.wt.exists()
alive_before = pgid is not None and not group_gone(pgid)
rc, out = f.cancel()
h.test_result("cancel: run started with a live group and a pinned worktree",
              started and alive_before and wt_before, "started=%r alive=%r wt=%r" % (started, alive_before, wt_before))
h.test_result("cancel: exits 0 with confirmed true", rc == 0 and out.get("confirmed") is True, "rc=%r out=%r" % (rc, out))
h.test_result("cancel: process group is gone", pgid is not None and group_gone(pgid))
h.test_result("cancel: pinned worktree directory is gone and git no longer lists it", f.clean())

# ---- T6: idempotent and safe on every exit path ----
f = Fixture("no-state")
rc, out = f.cancel()
h.test_result("cancel: no state dir exits 0 and leaves nothing", rc == 0 and f.clean(), "rc=%r" % rc)

f = Fixture("corrupt-state")
f.opt.mkdir(parents=True)
(f.opt / "state.json").write_text("{not json")
rc, out = f.cancel()
h.test_result("cancel: corrupt state exits 0 and leaves no pinned worktree", rc == 0 and f.clean(), "rc=%r" % rc)

for label, command in (("pass", "true"), ("fail", "false")):
    f = Fixture("finished-" + label, command)
    ok = f.start().returncode == 0 and wait_for(lambda: (f.opt / "result.json").exists(), 90)
    time.sleep(0.5)
    rc, out = f.cancel()
    h.test_result("cancel: finished %s run exits 0 and leaves no pinned worktree" % label,
                  ok and rc == 0 and f.clean(), "ok=%r rc=%r out=%r" % (ok, rc, out))

f = Fixture("twice", SLEEPER)
ok = f.start_live()
rc1, _ = f.cancel()
rc2, _ = f.cancel()
h.test_result("cancel: two calls in a row both exit 0", ok and rc1 == 0 and rc2 == 0 and f.clean(),
              "ok=%r rc=%r,%r" % (ok, rc1, rc2))

f = Fixture("dead-driver")
dead = subprocess.Popen(["true"])
dead.wait()
f.opt.mkdir(parents=True)
git(f.main, "worktree", "add", "-q", "--detach", str(f.wt))
head = git(f.ticket, "rev-parse", "HEAD")
(f.opt / "state.json").write_text(json.dumps({
    "version": 1, "status": "running", "ticket_worktree": str(f.ticket), "main_worktree": str(f.main),
    "pinned_worktree": str(f.wt), "head": head, "tree": "t", "digest": "d", "command": "true",
    "timeout_secs": 60, "pgid": dead.pid, "pid_start": "gone", "started_at": time.time()}))
rc, out = f.cancel()
h.test_result("cancel: stale state with a dead pid exits 0 and removes the pinned worktree",
              rc == 0 and f.clean(), "rc=%r out=%r" % (rc, out))

# ---- T7: pid reuse must not be signalled ----
f = Fixture("pid-reuse")
stranger = subprocess.Popen(["sleep", "300"], start_new_session=True)
STRAYS.append(stranger)
f.opt.mkdir(parents=True)
(f.opt / "state.json").write_text(json.dumps({
    "version": 1, "status": "running", "ticket_worktree": str(f.ticket), "main_worktree": str(f.main),
    "pinned_worktree": str(f.wt), "head": "h" * 40, "tree": "t", "digest": "d", "command": "true",
    "timeout_secs": 60, "pgid": stranger.pid, "pid_start": "not-the-real-start-time",
    "started_at": time.time()}))
f.cancel()
time.sleep(0.5)
h.test_result("cancel: a live process whose start time does not match is left alone",
              stranger.poll() is None and not group_gone(stranger.pid))

# ---- T8: a second start cancels the first ----
f = Fixture("restart", SLEEPER)
ok1 = f.start_live()
first = f.pgid()
ok2 = f.start_live()
second = f.pgid()
h.test_result("start: second start in the same scratch dir kills the first run's group",
              ok1 and ok2 and first is not None and second != first and group_gone(first),
              "first=%r second=%r" % (first, second))
h.test_result("start: only the new run's pinned worktree remains",
              f.wt.exists() and git(f.main, "worktree", "list", "--porcelain").count("/optimistic/wt") == 1)
f.cancel()

# ---- T9: contend ----
f = Fixture("contend-serial", SLEEPER, serial_only='"test_serial.py"')
ok = f.start_live()
pgid = f.pgid()
r = f.contend("tests/test_plain.py")
h.test_result("contend: non-serial path prints ok and leaves the run alive",
              ok and r == "ok" and pgid is not None and not group_gone(pgid), "out=%r" % r)
r = f.contend("tests/test_plain.py", "tests/test_serial.py")
h.test_result("contend: a serial-only basename prints cancelled", r == "cancelled", "out=%r" % r)
h.test_result("contend: the run is gone after cancelled", pgid is not None and group_gone(pgid) and f.clean())

f = Fixture("contend-idle", serial_only='"test_serial.py"')
r = f.contend("tests/test_serial.py")
h.test_result("contend: no live run prints ok", r == "ok", "out=%r" % r)

f = Fixture("contend-no-runall", SLEEPER)
ok = f.start_live()
pgid = f.pgid()
r = f.contend("tests/test_serial.py")
h.test_result("contend: absent tests/run_all.py prints ok and leaves the run alive",
              ok and r == "ok" and pgid is not None and not group_gone(pgid), "out=%r" % r)
f.cancel()

# ---- T12: queue ticket ----
f = Fixture("ticket", SLEEPER)
ok = f.start_live()
h.test_result("queue: a live runner holds one optimistic-check ticket", ok and len(f.tickets()) >= 1,
              "tickets=%r" % f.tickets())
f.cancel()
h.test_result("queue: no optimistic-check ticket remains after cancel", wait_for(lambda: not f.tickets(), 10),
              "tickets=%r" % f.tickets())

f = Fixture("ticket-ends", "true")
ok = f.start().returncode == 0 and wait_for(lambda: (f.opt / "result.json").exists(), 90)
h.test_result("queue: no optimistic-check ticket remains after the run ends",
              ok and wait_for(lambda: not f.tickets(), 10), "tickets=%r" % f.tickets())

# ---- cleanup ----
for fx in FIXTURES:
    try:
        fx.cancel()
    except Exception:
        pass
for p in STRAYS:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass
    p.wait()

h.summarize_and_exit()
