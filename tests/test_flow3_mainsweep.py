#!/usr/bin/env python3
"""
Tests for scripts/flow3/mainsweep.py (#792): the regression sweep that runs the full check on the default
branch's tip every `check.sweep_every` merges. Table tests for the pure rules, runner tests on a temp bare
origin with a fake check command, and the merge-stage trigger with an injected spawner. No network.
"""
import _test_harness  # noqa: F401  (isolates direct runs)

import io
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-mstest-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ.pop("FLOW3_CONFIG_HOME", None)
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import check_shape, checks, gitops, inbox, mainsweep, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

h = Harness("flow3 mainsweep")
NOW = "2026-12-10T00:00:00+00:00"


# ---------------------------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------------------------

for merges, every, want in [(None, 5, False), (0, 5, False), (4, 5, False), (5, 5, True), (9, 5, True),
                            (100, 0, False), (1, 1, True), (0, 1, False)]:
    h.test_result("sweep_due(%r, %d) is %s" % (merges, every, want), mainsweep.sweep_due(merges, every) is want)

for args, want in [(("", False, None, 5, False), "first"),
                   (("", False, None, 5, True), "due"),
                   (("abc", False, 3, 5, False), "lost"),
                   (("abc", False, 3, 0, False), "lost"),
                   (("abc", True, 5, 5, False), "due"),
                   (("abc", True, 4, 5, False), "not-due"),
                   (("abc", True, 4, 5, True), "due"),
                   (("abc", True, 9, 0, False), "off"),
                   (("abc", True, 0, 0, True), "due")]:
    h.test_result("decide%r is %s" % (args, want), mainsweep.decide(*args) == want,
                  mainsweep.decide(*args))

prev: Dict[str, Any] = {"repo": "r", "base": "main", "last_green": "old", "lost_anchor": "x",
                        "red": {"tip": "t0"}}
for outcome, check in [
    ("green", lambda s: s["last_green"] == "tip" and "red" not in s and "lost_anchor" not in s),
    ("first", lambda s: s["last_green"] == "tip" and "red" not in s),
    ("red", lambda s: s["last_green"] == "old" and s["red"]["tip"] == "tip" and s["red"]["suspects"] == ["a 1"]
     and s["red"]["merges"] == 1 and s["red"]["output_path"] == "/o" and s["red"]["at"] == NOW),
    ("lost", lambda s: s["last_green"] == "old" and s["lost_anchor"] == "old"),
]:
    got = mainsweep.next_state(prev, "tip", outcome, ["a 1"], NOW, output_path="/o")
    h.test_result("next_state(%s) sets the right fields, checked_at and keeps repo" % outcome,
                  check(got) and got["checked_at"] == NOW and got["repo"] == "r", repr(got))
h.test_result("next_state does not change its input", prev["last_green"] == "old" and "red" in prev)
h.test_result("next_state(red) takes an explicit merge count",
              mainsweep.next_state({}, "t", "red", ["a"], NOW, merges=7)["red"]["merges"] == 7)
try:
    mainsweep.next_state({}, "t", "purple", [], NOW)
    h.test_result("next_state rejects an unknown outcome", False)
except ValueError:
    h.test_result("next_state rejects an unknown outcome", True)

rep = mainsweep.red_report("main", {"tip": "0123456789abcdef", "suspects": ["aaa one", "bbb two"],
                                    "output_path": "/logs/x.log", "merges": 2})
h.test_result("red_report names the base, short tip, count, suspects and log",
              rep.splitlines()[0] == "main is RED: the full check failed on 0123456789ab (2 merge(s) since the "
              "last green sweep)." and "  aaa one" in rep and "  bbb two" in rep and "Output: /logs/x.log" in rep, rep)
many = mainsweep.red_report("main", {"tip": "t", "suspects": ["s%d" % i for i in range(60)]})
h.test_result("red_report caps the suspect list and says how many more",
              "  s49" in many and "  s50" not in many and "... and 10 more" in many and "(60 merge(s)" in many, many)
h.test_result("red_report with no suspects says so",
              "Suspects: none recorded" in mainsweep.red_report("main", {"tip": "t"}))

h.test_result("inbox_line is None when not red", mainsweep.inbox_line({"last_green": "x"}) is None)
line = mainsweep.inbox_line({"repo": "r", "base": "main", "red": {"tip": "0123456789abcdef", "suspects": ["a", "b"]}})
h.test_result("inbox_line wording", line == "r: main is red since the sweep at 0123456789ab: 2 suspect merge(s); "
              "see `python3 -m scripts.flow3 main-check --status`", repr(line))

HOLD_RED = "The default branch is red: the full check failed on %s (%d merges since the last green sweep)."
for label, state, every, want in [
    ("no red", {"last_green": "x"}, 5, None),
    ("empty state", {}, 5, None),
    ("red", {"red": {"tip": "0123456789abcdef", "suspects": ["a", "b", "c"], "merges": 3}}, 5,
     HOLD_RED % ("0123456789ab", 3)),
    ("red, count from the suspects", {"red": {"tip": "0123456789abcdef", "suspects": ["a", "b"]}}, 5,
     HOLD_RED % ("0123456789ab", 2)),
    ("red with missing fields", {"red": {}}, 5, HOLD_RED % ("(unknown)", 0)),
    ("red with a bad merge count", {"red": {"tip": "t", "merges": "lots", "suspects": ["a"]}}, 5,
     HOLD_RED % ("t", 1)),
    ("red that is not an object", {"red": "yes"}, 5, None),
    ("red with sweep_every 0 (an old red is ignored)", {"red": {"tip": "t", "merges": 1}}, 0, None),
]:
    got = mainsweep.merge_hold(state, every)
    h.test_result("merge_hold: %s" % label, got == want, repr(got))
h.test_result("merge_hold defaults to the default sweep_every",
              mainsweep.merge_hold({"red": {"tip": "t", "merges": 1}}) == HOLD_RED % ("t", 1))

h.test_result("a sweep waits in the main lane", check_shape.lane_for(mainsweep.MODE, "just check") == "main")


# ---------------------------------------------------------------------------------------------
# Runner, on a temp bare origin with a fake check
# ---------------------------------------------------------------------------------------------

def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


CHECK_PY = '''
import os, sys
d, mode = sys.argv[1], sys.argv[2]
open(d + "/runs", "a").write(mode + " " + os.getcwd() + "\\n")
code = open(d + "/exit").read().strip() if os.path.exists(d + "/exit") else "0"
print("fake check", mode)
sys.exit(int(code))
'''


class Repo:
    def __init__(self, name: str, every: int = 3, install: Optional[str] = None) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        self.origin = TMP / "owner" / (name + ".git")
        self.origin.parent.mkdir(exist_ok=True)
        self.clone = TMP / name
        self.pusher = TMP / (name + "-pusher")
        sh(["git", "init", "--bare", "-q", "-b", "main", str(self.origin)], TMP)
        sh(["git", "clone", "-q", str(self.origin), str(self.clone)], TMP)
        self._ident(self.clone)
        (self.clone / "README.md").write_text("hi\n")
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "clone", "-q", str(self.origin), str(self.pusher)], TMP)
        self._ident(self.pusher)
        self.n = 0
        self.cfg = SimpleNamespace(base="main", install=install, check_timeout_secs=120, check_sweep_every=every,
                                   check_full="python3 %s/check.py %s full" % (self.ctl, self.ctl))

    @staticmethod
    def _ident(path: Path) -> None:
        for k, v in (("user.name", "t"), ("user.email", "t@example.invalid")):
            sh(["git", "config", k, v], path)

    def land(self, count: int = 1) -> None:
        """Land `count` commits on origin/main from another clone (each one a 'merge')."""
        sh(["git", "pull", "-q", "--ff-only", "origin", "main"], self.pusher)
        for _ in range(count):
            self.n += 1
            (self.pusher / ("m%d.txt" % self.n)).write_text("m\n")
            sh(["git", "add", "-A"], self.pusher)
            sh(["git", "commit", "-q", "-m", "merge %d" % self.n], self.pusher)
        sh(["git", "push", "-q", "origin", "main"], self.pusher)

    def tip(self) -> str:
        return sh(["git", "rev-parse", "main"], self.origin)

    def runs(self, mode: str = "full") -> int:
        p = self.ctl / "runs"
        return [ln.split()[0] for ln in p.read_text().splitlines()].count(mode) if p.exists() else 0

    def state(self) -> Dict[str, Any]:
        return mainsweep.read_state(self.clone)

    def sweep(self, force: bool = False) -> Any:
        out, err = io.StringIO(), io.StringIO()
        code = mainsweep.run(self.clone, self.cfg, force=force, out=out, err=err)
        return code, out.getvalue(), err.getvalue()


r = Repo("first")
path = mainsweep.state_path(r.clone)
h.test_result("state file lives in the config home as <owner>.<name>.sweep.json",
              path == TMP / "claude-helpers" / "owner.first.sweep.json", str(path))
code, out, err = r.sweep()
st = r.state()
h.test_result("first run: records the tip as the starting point, runs nothing, exit 0",
              code == 0 and st.get("last_green") == r.tip() and r.runs() == 0 and "starting point" in out
              and st.get("repo") == "first" and st.get("base") == "main", out + err)

r.land(2)
code, out, err = r.sweep()
h.test_result("not due: exit 0, nothing run, last green unchanged",
              code == 0 and r.runs() == 0 and "Not due: 2 merge(s)" in out and r.state()["last_green"] != r.tip(),
              out + err)

r.land(1)
code, out, err = r.sweep()
wts = sh(["git", "worktree", "list", "--porcelain"], r.clone)
h.test_result("due and green: the full check runs once in a sweep, last_green moves to the tip",
              code == 0 and r.runs() == 1 and r.state()["last_green"] == r.tip() and "Green" in out, out + err)
h.test_result("due and green: the throwaway worktree is removed",
              wts.count("worktree ") == 1, wts)
h.test_result("due and green: the check ran outside the repo checkout",
              str(r.clone) not in (r.ctl / "runs").read_text().splitlines()[-1].split(" ", 1)[1])
h.test_result("due and green: the pass is on record for the tip's tree",
              checks.pass_on_record("first", gitops.tree_id(r.clone, r.tip()), [r.cfg.check_full]))

# A pass already on record for the tip's tree: green with no run.
r.land(3)
sh(["git", "fetch", "-q", "origin"], r.clone)
checks.record_pass("first", gitops.tree_id(r.clone, r.tip()), r.cfg.check_full)
code, out, err = r.sweep()
h.test_result("due with a pass on record: green, nothing run",
              code == 0 and r.runs() == 1 and r.state()["last_green"] == r.tip() and "nothing run" in out, out + err)

# Red.
r.land(3)
(r.ctl / "exit").write_text("1")
code, out, err = r.sweep()
st = r.state()
red = st.get("red") or {}
h.test_result("due and red: exit 1, the report goes to stderr with the suspects",
              code == 1 and "main is RED" in err and "merge 9" in err and "merge 7" in err and "merge 6" not in err,
              out + err)
h.test_result("due and red: state keeps last_green and records the tip, three suspects and the log",
              st["last_green"] != r.tip() and red.get("tip") == r.tip() and len(red.get("suspects", [])) == 3
              and red.get("merges") == 3 and Path(red.get("output_path", "")).is_file(), repr(st))
h.test_result("red: the inbox shows one red line for this repo",
              any(ln.startswith("first: main is red since the sweep at %s" % r.tip()[:12])
                  for ln in mainsweep.red_lines("first")) and mainsweep.red_lines("nope") == [])
rendered = inbox.render(inbox.collect("first"))
h.test_result("red: the inbox render has a DEFAULT BRANCH RED block", "DEFAULT BRANCH RED (1)" in rendered, rendered)
status_out = io.StringIO()
mainsweep.status(r.clone, r.cfg, out=status_out)
h.test_result("--status shows the red report and the last green sweep",
              "main is RED" in status_out.getvalue() and "Last green sweep" in status_out.getvalue(),
              status_out.getvalue())

# A later green clears red.
(r.ctl / "exit").write_text("0")
code, out, err = r.sweep(force=True)
h.test_result("--force runs even when not due; green clears red",
              code == 0 and "red" not in r.state() and r.state()["last_green"] == r.tip()
              and mainsweep.red_lines("first") == [], out + err)

# A second sweep while one holds the lock.
r.land(3)
before = r.runs()
with nonblocking_flock(mainsweep._lock_path(path)):  # type: ignore[arg-type]
    h.test_result("is_running sees a held lock", mainsweep.is_running(r.clone))
    code, out, err = r.sweep()
h.test_result("second sweep refused while one runs: exit 0, nothing run",
              code == 0 and r.runs() == before and "already running" in out, out + err)
h.test_result("is_running is False once released", not mainsweep.is_running(r.clone))

# Lost anchor: history rewritten under the last green sweep.
lost = Repo("lost")
lost.sweep()  # starting point at init
lost.land(1)
code, _, _ = lost.sweep(force=True)
anchor = lost.state()["last_green"]
sh(["git", "fetch", "-q", "origin"], lost.pusher)
sh(["git", "reset", "-q", "--hard", "HEAD~1"], lost.pusher)
(lost.pusher / "rewritten.txt").write_text("r\n")
sh(["git", "add", "-A"], lost.pusher)
sh(["git", "commit", "-q", "-m", "rewritten"], lost.pusher)
sh(["git", "push", "-q", "--force", "origin", "main"], lost.pusher)
code, out, err = lost.sweep()
h.test_result("lost anchor: the tip is checked even though only one commit landed",
              code == 0 and lost.runs() == 2 and lost.state()["last_green"] == lost.tip()
              and "no longer in main's history" in out and "lost_anchor" not in lost.state(), out + err)
(lost.ctl / "exit").write_text("1")
lost.land(1)
st0 = mainsweep.read_state(lost.clone)
st0["last_green"] = anchor  # point back at the rewritten commit again
mainsweep.write_state(mainsweep.state_path(lost.clone), st0)  # type: ignore[arg-type]
code, out, err = lost.sweep()
red = lost.state().get("red") or {}
h.test_result("lost anchor, red: suspects are the merges since the shared base",
              code == 1 and [s.split(" ", 1)[1] for s in red.get("suspects", [])] == ["merge 2", "rewritten"]
              and lost.state().get("lost_anchor") == anchor, out + err + repr(lost.state()))

# sweep_every: 0.
off = Repo("off", every=0)
code, out, err = off.sweep()
h.test_result("sweep_every 0: nothing recorded or run, exit 0",
              code == 0 and "is 0 (off)" in out and off.state() == {} and off.runs() == 0, out + err)

# sweep_every: 0 with a red and no green sweep recorded: status shows the red, and says no sweep is due.
off_red = Repo("offred", every=0)
mainsweep.write_state(mainsweep.state_path(off_red.clone), {  # type: ignore[arg-type]
    "red": {"tip": off_red.tip(), "suspects": [], "merges": 0, "output_path": "", "at": "x"}})
off_red_out = io.StringIO()
mainsweep.status(off_red.clone, off_red.cfg, out=off_red_out)
h.test_result("sweep_every 0, red with no green: status says off, Due no, and still shows the red",
              "check.sweep_every: 0 (off)" in off_red_out.getvalue() and "Due: no" in off_red_out.getvalue()
              and "is RED" in off_red_out.getvalue(), off_red_out.getvalue())

# The install runs first in the throwaway worktree; a failed install is a fault, not red.
inst = Repo("inst", every=1, install="python3 -c 'import sys; sys.exit(3)'")
inst.sweep()
inst.land(1)
code, out, err = inst.sweep()
h.test_result("failed install: exit 2, one line, state unchanged, check not run",
              code == 2 and "install command failed" in err and "red" not in inst.state() and inst.runs() == 0,
              out + err)

# No origin: nothing.
bare = TMP / "no-origin"
bare.mkdir()
sh(["git", "init", "-q", "-b", "main", str(bare)], TMP)
code = mainsweep.run(bare, r.cfg, out=io.StringIO(), err=io.StringIO())
h.test_result("no origin: exit 0, no state path", code == 0 and mainsweep.state_path(bare) is None)

# current_hold: reads the state file and fails open.
hold_repo = Repo("hold")
hold_path = mainsweep.state_path(hold_repo.clone)
assert hold_path is not None
herr = io.StringIO()
h.test_result("current_hold: no state file never holds",
              mainsweep.current_hold(hold_repo.clone, 5, herr) is None and herr.getvalue() == "")
mainsweep.write_state(hold_path, {"last_green": "a", "red": {"tip": "b" * 40, "merges": 4}})
h.test_result("current_hold: a red state holds",
              mainsweep.current_hold(hold_repo.clone, 5) == HOLD_RED % ("b" * 12, 4))
h.test_result("current_hold: sweep_every 0 never holds", mainsweep.current_hold(hold_repo.clone, 0) is None)
hold_path.write_text("{broken")
herr = io.StringIO()
h.test_result("current_hold: an unreadable state never holds, with one line on err",
              mainsweep.current_hold(hold_repo.clone, 5, herr) is None
              and len(herr.getvalue().strip().splitlines()) == 1 and "not held" in herr.getvalue(), herr.getvalue())
h.test_result("current_hold: no origin never holds", mainsweep.current_hold(bare, 5) is None)

# A git fault (base branch missing on origin): exit 2.
miss = Repo("miss")
miss.cfg.base = "nosuch"
code, out, err = miss.sweep()
h.test_result("git fault: exit 2 with one line", code == 2 and err.strip() and len(err.strip().splitlines()) == 1,
              out + err)


# ---------------------------------------------------------------------------------------------
# The merge-stage trigger
# ---------------------------------------------------------------------------------------------

def journal(flow: FlowDir) -> str:
    p = flow.path / "journal.md"
    return p.read_text() if p.exists() else ""


trig = Repo("trig", every=2)
flow = FlowDir.create("trig", 1, "Trigger", trig.clone)
calls: List[Any] = []


def spawner(args: List[str], log: Path) -> int:
    calls.append((args, log))
    return 4242


def ctx() -> Any:
    sh(["git", "fetch", "-q", "origin"], trig.clone)
    return SimpleNamespace(cfg=trig.cfg, repo_root=trig.clone, flow=flow)


mainsweep.start_if_due(ctx(), spawner=spawner)
h.test_result("trigger with no anchor records the starting point and spawns nothing",
              calls == [] and trig.state().get("last_green") == trig.tip() and "starting point" in journal(flow))
trig.land(1)
mainsweep.start_if_due(ctx(), spawner=spawner)
h.test_result("trigger not due: no spawn", calls == [])
trig.land(1)
mainsweep.start_if_due(ctx(), spawner=spawner)
h.test_result("trigger due: spawns main-check for the repo root and journals one line",
              len(calls) == 1 and calls[0][0] == ["main-check", "--repo-root", str(trig.clone)]
              and "Started a full check of main: 2 merges" in journal(flow), repr(calls))


def broken(args: List[str], log: Path) -> int:
    raise OSError("spawn exploded")


mainsweep.start_if_due(ctx(), spawner=broken)
h.test_result("trigger: a spawner fault does not raise and is journaled",
              "was not started: spawn exploded" in journal(flow))
trig.cfg.check_sweep_every = 0
n = len(calls)
mainsweep.start_if_due(ctx(), spawner=spawner)
h.test_result("trigger: sweep_every 0 does nothing", len(calls) == n)
mainsweep.start_if_due(SimpleNamespace(cfg=None, repo_root=trig.clone, flow=flow), spawner=spawner)
h.test_result("trigger: a bad context does not raise", True)


# ---------------------------------------------------------------------------------------------
# The root-based trigger (`start_if_due_at`), run by `main-check --start-if-due` from /cleanup
# ---------------------------------------------------------------------------------------------

at = Repo("at", every=2)
at_calls: List[Any] = []


def at_spawner(args: List[str], log: Path) -> int:
    at_calls.append((args, log))
    return 1


def at_fetch() -> None:
    sh(["git", "fetch", "-q", "origin"], at.clone)


def at_run(spawn: Any = at_spawner) -> Any:
    at_fetch()
    return mainsweep.start_if_due_at(at.clone, at.cfg, spawner=spawn)


def at_off() -> Any:
    at.cfg.check_sweep_every = 0
    try:
        return at_run()
    finally:
        at.cfg.check_sweep_every = 2


def at_running() -> Any:
    with nonblocking_flock(mainsweep._lock_path(mainsweep.state_path(at.clone))):  # type: ignore[arg-type]
        return at_run()


def at_broken() -> Any:
    def boom(args: List[str], log: Path) -> int:
        raise OSError("spawn exploded")
    return at_run(boom)


def anchor_below_tip(n: int) -> None:
    """Record the last green sweep `n` first-parent commits below origin/main's tip."""
    at_fetch()
    st_at = mainsweep.read_state(at.clone)
    st_at["last_green"] = sh(["git", "rev-parse", "origin/main~%d" % n], at.clone)
    mainsweep.write_state(mainsweep.state_path(at.clone), st_at)  # type: ignore[arg-type]


# (name, setup, call, expected outcome, merges or None for any, spawns so far after the call)
for name, setup, call, want, merges, spawns in [
    ("no anchor: records the starting point, not-due", lambda: None, at_run, "not-due", 0, 0),
    ("off", lambda: at.land(5), at_off, "off", None, 0),
    ("not due", lambda: anchor_below_tip(1), at_run, "not-due", 1, 0),
    ("due: spawns once", lambda: anchor_below_tip(5), at_run, "started", 5, 1),
    ("already running: no spawn", lambda: None, at_running, "running", 5, 1),
    ("spawner raises: fault, no exception", lambda: None, at_broken, "fault", None, 1),
]:
    setup()
    try:
        res, raised = call(), ""
    except Exception as exc:  # the rule under test: it never raises
        res, raised = None, repr(exc)
    ok = (res is not None and res.outcome == want and len(at_calls) == spawns
          and (merges is None or res.merges == merges))
    h.test_result("start_if_due_at: %s" % name, ok, raised or repr(res))
h.test_result("start_if_due_at: no anchor records the tip as last_green",
              bool(mainsweep.read_state(at.clone).get("last_green")))
h.test_result("start_if_due_at: due spawns main-check for the repo root, logging to spawn.log",
              at_calls[0][0] == ["main-check", "--repo-root", str(at.clone)]
              and at_calls[0][1] == mainsweep.spawn_log(at.clone, "main")
              and at_calls[0][1].name == "spawn.log", repr(at_calls))
h.test_result("start_if_due_at: a fault carries the error text",
              "spawn exploded" in at_broken().detail)
nobody = TMP / "at-no-origin"
nobody.mkdir()
sh(["git", "init", "-q", "-b", "main", str(nobody)], TMP)
h.test_result("start_if_due_at: no origin is no-origin, nothing spawned",
              mainsweep.start_if_due_at(nobody, at.cfg, spawner=at_spawner).outcome == "no-origin"
              and len(at_calls) == 1)

R = mainsweep.StartResult
for res, want in [
    (R("started", 5, 5, log=Path("/l/spawn.log")),
     "Default-branch sweep: started in the background (log: /l/spawn.log)."),
    (R("not-due", 5, 2), "Default-branch sweep: not due (2 of 5 merges since the last green sweep)."),
    (R("not-due", 5, 0, first_tip="abc"), "Default-branch sweep: not due (0 of 5 merges since the last green sweep)."),
    (R("off", 0), "Default-branch sweep: off (check.sweep_every is 0)."),
    (R("running", 5, 7), "Default-branch sweep: already running."),
    (R("fault", 5, detail="x"), None),
    (R("no-origin", 5), None),
]:
    h.test_result("start_line(%s) wording" % res.outcome, mainsweep.start_line(res) == want,
                  repr(mainsweep.start_line(res)))


# ---------------------------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------------------------

def cfg_with(lines: List[str]) -> Any:
    d = Path(temp_dir(prefix="flow3-mscfg-"))
    sh(["git", "init", "-q", "-b", "main", str(d)], TMP)
    (d / ".claude").mkdir()
    (d / ".claude" / "flow.yaml").write_text("\n".join(["provider: local", "check:", "  fast: 'true'",
                                                        "  full: 'true'"] + lines) + "\n")
    return repoconfig.load(d)


h.test_result("check.sweep_every defaults to 5", cfg_with([]).check_sweep_every == 5)
h.test_result("check.sweep_every 0 is accepted", cfg_with(["  sweep_every: 0"]).check_sweep_every == 0)
for bad in ("-1", "true", "'5'", "2.5"):
    try:
        cfg_with(["  sweep_every: " + bad])
        h.test_result("check.sweep_every %s is refused" % bad, False)
    except repoconfig.ConfigError as exc:
        h.test_result("check.sweep_every %s is refused" % bad, "sweep_every" in str(exc), str(exc))
h.test_result("doctor line names the setting and the last green sweep",
              "check.sweep_every is 3" in mainsweep.doctor_line(r.clone, 3) and r.state()["last_green"][:12]
              in mainsweep.doctor_line(r.clone, 3))
h.test_result("doctor line for 0 says off", "off" in mainsweep.doctor_line(r.clone, 0))

h.summarize_and_exit()
