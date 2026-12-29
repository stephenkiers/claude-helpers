#!/usr/bin/env python3
"""
Tests for a red of the default branch saved by a flow (`mainsweep.report_red`, #1509): it is saved while a sweep
runs, only a real green check of that commit or a newer one clears it, and the trigger checks again once main has
moved past it. Temp bare origin, fake check command, injected spawner. No network.
"""
import _test_harness  # noqa: F401  (isolates direct runs)

import io
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-msred-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ.pop("FLOW3_CONFIG_HOME", None)
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import checks, gitops, mainsweep  # noqa: E402

h = Harness("flow3 mainsweep red record")


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Repo:
    """A bare origin and a clone; the full check fails while the `fail` file exists."""

    def __init__(self, name: str, every: int) -> None:
        self.name = name
        self.origin = TMP / "owner" / (name + ".git")
        self.origin.parent.mkdir(exist_ok=True)
        self.clone = TMP / name
        self.fail = TMP / (name + "-fail")
        sh(["git", "init", "--bare", "-q", "-b", "main", str(self.origin)], TMP)
        sh(["git", "clone", "-q", str(self.origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        self.n = 0
        self.cfg = SimpleNamespace(base="main", install=None, check_timeout_secs=120, check_sweep_every=every,
                                   check_full="test ! -e %s" % self.fail)
        self.land()

    def land(self) -> str:
        """One more commit on origin/main (the push also updates the clone's origin/main)."""
        self.n += 1
        (self.clone / ("m%d.txt" % self.n)).write_text("m\n")
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "merge %d" % self.n], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        return sh(["git", "rev-parse", "HEAD"], self.clone)

    def sweep(self, force: bool = False) -> int:
        return mainsweep.run(self.clone, self.cfg, force=force, out=io.StringIO(), err=io.StringIO())

    def report(self, tip: str) -> Any:
        """`report_red` on a thread, so one that waits for the sweep's lock fails here and does not hang."""
        got: List[Any] = []
        log = TMP / (self.name + "-red.log")
        log.write_text("FAILED tests/test_x.py::test_a\n")
        worker = threading.Thread(daemon=True, target=lambda: got.append(mainsweep.report_red(
            self.clone, "main", tip, ["tests/test_x.py"], {"tests/test_x.py": ["test_a"]}, str(log), "flow 1")))
        worker.start()
        worker.join(30)
        return got[0] if got else None

    def red_tip(self) -> str:
        return str((mainsweep.read_state(self.clone).get("red") or {}).get("tip") or "")


# -- T17: saved while a sweep holds the lock; only a real green of the same or a newer commit clears it ------
def saved_during_a_sweep() -> None:
    r = Repo("during", every=1)
    r.sweep()  # starting point
    r.land()
    seen: List[Any] = []
    real_run = checks.run

    def run_while_main_breaks(*args: Any, **kwargs: Any) -> Any:
        if not seen:  # the sweep holds its lock and is checking the older commit
            newer = r.land()
            seen.extend([newer, r.report(newer), r.red_tip()])
        return real_run(*args, **kwargs)

    checks.run = run_while_main_breaks  # type: ignore[assignment]
    try:
        code = r.sweep()
    finally:
        checks.run = real_run  # type: ignore[assignment]
    newer, saved, on_disk = seen
    h.test_result("report_red saves the red while the sweep's lock is held",
                  saved is True and on_disk == newer, repr(seen))
    h.test_result("a green sweep of an older commit keeps the red",
                  code == 0 and r.red_tip() == newer and mainsweep.current_hold(r.clone, 1) is not None,
                  repr(mainsweep.read_state(r.clone)))
    r.sweep(force=True)
    h.test_result("a real green check of the same commit clears the red",
                  r.red_tip() == "" and mainsweep.current_hold(r.clone, 1) is None,
                  repr(mainsweep.read_state(r.clone)))
    reported = r.land()
    saved = r.report(reported)
    before = r.red_tip()
    r.land()
    r.sweep(force=True)
    h.test_result("a real green check of a newer commit clears the red",
                  saved is True and before == reported and r.red_tip() == "",
                  repr(mainsweep.read_state(r.clone)))


# -- T18: the trigger, a red with no last green commit, and a recorded pass ----------------------------------
def red_and_the_trigger() -> None:
    r = Repo("trigger", every=100)  # never due by the merge count
    spawned: List[Any] = []

    def trigger() -> str:
        return mainsweep.start_if_due_at(r.clone, r.cfg, spawner=lambda args, log: spawned.append(args) or 1).outcome

    tip = sh(["git", "rev-parse", "HEAD"], r.clone)
    saved = r.report(tip)
    first = trigger()
    state = mainsweep.read_state(r.clone)
    h.test_result("red with no last green: the trigger at the red commit starts nothing and keeps the red",
                  saved is True and first != "started" and spawned == [] and r.red_tip() == tip
                  and not state.get("last_green"), repr((first, state)))

    checks.record_pass(r.name, gitops.tree_id(r.clone, tip), r.cfg.check_full)
    r.fail.write_text("x")
    r.sweep(force=True)
    h.test_result("a recorded pass does not clear a red for the same commit", r.red_tip() == tip,
                  repr(mainsweep.read_state(r.clone)))
    r.sweep()
    state = mainsweep.read_state(r.clone)
    h.test_result("red with no last green: a sweep does not take the tip as a starting point",
                  r.red_tip() == tip and not state.get("last_green"), repr(state))

    r.land()
    moved = trigger()
    h.test_result("red with no last green: the trigger starts a check once main has moved past it",
                  moved == "started" and len(spawned) == 1, repr((moved, spawned)))

    r.fail.unlink()
    r.sweep(force=True)  # green: a last green commit is now recorded
    tip = r.land()
    saved = r.report(tip)
    del spawned[:]
    before = trigger()
    h.test_result("red after a green: the trigger starts nothing while main is at the red commit",
                  saved is True and before != "started" and spawned == [], repr((saved, before, spawned)))
    r.land()
    after = trigger()
    h.test_result("red after a green: the trigger starts a check once main has moved past it",
                  after == "started" and len(spawned) == 1, repr((after, spawned)))


for scenario in (saved_during_a_sweep, red_and_the_trigger):
    try:
        scenario()
    except Exception as exc:  # one scenario failing must not hide the other
        h.test_result("%s ran to the end" % scenario.__name__, False, repr(exc))

h.summarize_and_exit()
