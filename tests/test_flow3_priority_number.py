#!/usr/bin/env python3
"""Ticket priority is a whole number 0-100, default 30 (#1129): the flow3 side.

Written from the plan's statements (specs 1-11), not from the implementation:
  - parse and read (scripts.flow3.tickets: parse_priority, read_priority, band)
  - the registry (old word rows, None means "not given", 0 survives, higher first)
  - the driver CLI (`run --priority N`, the `priority` subcommand)
  - the runner's model-slot band (FLOW3_PRIORITY read as a number, waiter files hold a band name)
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import json
import os
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-priority-number-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ.pop("FLOW3_PRIORITY", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli as flow3_cli  # noqa: E402
from scripts.flow3 import runner  # noqa: E402
from scripts.flow3 import tickets  # noqa: E402

h = Harness("flow3 priority is a number 0-100")
FLOW3_HOME = Path(os.environ["FLOW3_HOME"])


def t(n: int) -> str:
    return "2026-01-01T%02d:%02d:00+00:00" % (n // 60, n % 60)


def row(repo: str, issue: int):
    return next((r for r in tickets.load(repo) if r["issue"] == issue), None)


def raises(fn, exc=ValueError) -> bool:
    try:
        fn()
    except exc:
        return True
    return False


@contextlib.contextmanager
def env_priority(value):
    """Set (or unset, for None) FLOW3_PRIORITY for the block and restore it afterwards."""
    old = os.environ.get("FLOW3_PRIORITY")
    if value is None:
        os.environ.pop("FLOW3_PRIORITY", None)
    else:
        os.environ["FLOW3_PRIORITY"] = value
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("FLOW3_PRIORITY", None)
        else:
            os.environ["FLOW3_PRIORITY"] = old


# --- 1. read_priority: words map to numbers; anything unreadable is 30; never raises ---
words = [tickets.read_priority(w) for w in ("urgent", "high", "normal", "low")]
h.test_result("1. read_priority maps urgent/high/normal/low to 100/65/30/10", words == [100, 65, 30, 10], str(words))
h.test_result("1. read_priority keeps 0 and 70", tickets.read_priority(0) == 0 and tickets.read_priority(70) == 70)
junk: list = []
for value in (True, 150, "junk", None):
    try:
        junk.append(tickets.read_priority(value))
    except Exception as exc:  # noqa: BLE001
        junk.append(repr(exc))
h.test_result("1. read_priority gives 30 for True, 150, 'junk' and None without raising",
              junk == [30, 30, 30, 30], str(junk))

# --- 2. parse_priority: strict input parser ---
parsed = [tickets.parse_priority(v) for v in (70, "70", " 70 ")]
h.test_result("2. parse_priority returns 70 for 70, '70' and ' 70 '", parsed == [70, 70, 70], str(parsed))
h.test_result("2. parse_priority returns 100 for 'URGENT'", tickets.parse_priority("URGENT") == 100)
bad = [v for v in (True, 70.5, "70.5", -1, 101, "junk") if not raises(lambda v=v: tickets.parse_priority(v))]
h.test_result("2. parse_priority raises ValueError for True, 70.5, '70.5', -1, 101 and 'junk'", bad == [], str(bad))

# --- 3. band ---
bands = [tickets.band(p) for p in (100, 99, 65, 64, 30, 29, 0)]
h.test_result("3. band gives urgent/high/high/normal/normal/low/low for 100/99/65/64/30/29/0",
              bands == ["urgent", "high", "high", "normal", "normal", "low", "low"], str(bands))

# --- 4. an old registry with word priorities loads as numbers; a bogus priority loads as 30 ---
reg4 = FLOW3_HOME / "repo4" / "tickets.json"
reg4.parent.mkdir(parents=True)
reg4.write_text(json.dumps([
    {"issue": n, "title": "", "priority": p, "requires": [], "related": [], "added": t(n), "state": "queued",
     "source": "tower"}
    for n, p in ((1, "urgent"), (2, "high"), (3, "normal"), (4, "low"))
]))
loaded4 = [r["priority"] for r in tickets.load("repo4")]
h.test_result("4. a tickets.json holding urgent/high/normal/low loads as 100/65/30/10",
              loaded4 == [100, 65, 30, 10], str(loaded4))
tickets.set_priority("repo4", 1, 99)  # any later save
on_disk = [r["priority"] for r in json.loads(reg4.read_text())]
h.test_result("4. after a later save the file holds ints only",
              on_disk == [99, 65, 30, 10] and all(type(p) is int for p in on_disk), str(on_disk))
res4 = tickets.backfill("repo4b", [{"issue": 40, "priority": "bogus", "state": "queued", "title": "Legacy"}],
                        flows=[])
r40 = row("repo4b", 40)
h.test_result("4. a legacy row with priority 'bogus' is imported at 30, not reported invalid",
              res4["invalid"] == [] and res4["imported"] == [40] and r40 is not None and r40["priority"] == 30,
              f"result={res4}, row={r40}")

# --- 5. no priority gives 30; 0 survives load, priority_of and effective_priorities ---
tickets.add("repo5", 1, "no priority given", now=t(1))
tickets.add("repo5", 2, "zero", priority=0, now=t(2))
r1, r2 = row("repo5", 1), row("repo5", 2)
h.test_result("5. a new row created with no priority has priority 30", r1 is not None and r1["priority"] == 30, str(r1))
eff5 = tickets.effective_priorities(tickets.load("repo5"))
h.test_result("5. a row created at 0 keeps 0 through load, priority_of and effective_priorities",
              r2 is not None and r2["priority"] == 0 and tickets.priority_of("repo5", 2) == 0 and eff5[2] == 0,
              f"row={r2}, prio={tickets.priority_of('repo5', 2)}, eff={eff5}")

# --- 6. adopting a stored row: no priority keeps it, an explicit one replaces it ---
# A row flow3 started (a terminal run with a live flow dir), stored at 70, is adopted by a later Tower
# add. The flow dir matters: with none, the row counts as abandoned and a fresh Tower row replaces it.
from scripts.flow3.state import FlowDir  # noqa: E402
root6 = TMP / "root6"
root6.mkdir()
for issue in (1, 2):
    FlowDir.create("repo6", issue, "started from a terminal", root6)
    tickets.set_priority("repo6", issue, 70)
tickets.ensure("repo6", 1, "ensured again", state="launched", source="flow3", now=t(3))
after_ensure = row("repo6", 1)["priority"]
tickets.add("repo6", 1, "adopted by Tower", now=t(4))
h.test_result("6. a row stored at 70, adopted by add/ensure with no priority, stays 70",
              after_ensure == 70 and row("repo6", 1)["priority"] == 70, f"ensure={after_ensure}, row={row('repo6', 1)}")
tickets.add("repo6", 2, "adopted with a priority", priority=30, now=t(5))
h.test_result("6. the same row adopted with an explicit 30 becomes 30", row("repo6", 2)["priority"] == 30,
              str(row("repo6", 2)))

# --- 7. inheritance takes the highest live dependant; higher launches first ---
tickets.add("repo7", 1, "base", priority=10, now=t(1))
tickets.add("repo7", 2, "dependant", priority=80, requires=[1], now=t(2))
eff7 = tickets.effective_priorities(tickets.load("repo7"))
h.test_result("7. a ticket at 10 required by a live ticket at 80 has effective priority 80", eff7[1] == 80, str(eff7))
queued7 = [
    {"issue": 11, "title": "", "priority": 65, "requires": [], "related": [], "added": t(1), "state": "queued"},
    {"issue": 12, "title": "", "priority": 70, "requires": [], "related": [], "added": t(2), "state": "queued"},
]
pick7 = tickets.next_to_launch(queued7, [], 1)
h.test_result("7. next_to_launch picks a queued ticket at 70 before one at 65",
              [r["issue"] for r in pick7["launch"]] == [12], str(pick7))


# --- driver CLI helpers ---
class Stubs:
    """Stubs cmd_run's repo checks and the detached launch, recording FLOW3_PRIORITY at launch time."""

    def __init__(self) -> None:
        self.seen: list = []
        self._saved: dict = {}

    def __enter__(self):
        self._saved = {
            "doctor": flow3_cli.repoconfig.doctor_passed,
            "warn": flow3_cli._warn_ignored_config,
            "detach": flow3_cli._detach,
        }
        flow3_cli.repoconfig.doctor_passed = lambda root: True  # type: ignore[assignment]
        flow3_cli._warn_ignored_config = lambda root: None  # type: ignore[assignment]
        flow3_cli._detach = lambda flow, extra: self.seen.append(os.environ.get("FLOW3_PRIORITY")) or 0  # type: ignore[assignment]
        return self

    def __exit__(self, *exc):
        flow3_cli.repoconfig.doctor_passed = self._saved["doctor"]  # type: ignore[assignment]
        flow3_cli._warn_ignored_config = self._saved["warn"]  # type: ignore[assignment]
        flow3_cli._detach = self._saved["detach"]  # type: ignore[assignment]
        return False


def run_args(repo: str, issue: int, root: Path, priority=None):
    return types.SimpleNamespace(issue=issue, repo=repo, repo_root=str(root), title="T%d" % issue, detach=True,
                                 priority=priority)


def flow_dirs(repo: str) -> list:
    d = FLOW3_HOME / repo
    return sorted(p.name for p in d.iterdir() if p.is_dir()) if d.exists() else []


root8 = TMP / "root8"
root8.mkdir()

# --- 8. run --priority 70 over a Tower-queued row at 30, with FLOW3_PRIORITY=low inherited ---
tickets.add("repo8", 81, "queued by Tower", priority=30, now=t(1))
with env_priority("low"), Stubs() as s8:
    rc8 = flow3_cli.cmd_run(run_args("repo8", 81, root8, flow3_cli.priority_arg("70")), {}, lambda f: None)
    r81 = row("repo8", 81)
h.test_result("8. run --priority 70 on a Tower-queued row at 30 leaves the row at 70",
              rc8 == 0 and r81 is not None and r81["priority"] == 70, f"rc={rc8}, row={r81}")
h.test_result("8. the drive runs with FLOW3_PRIORITY '70' even when the caller held FLOW3_PRIORITY=low",
              s8.seen == ["70"], str(s8.seen))

# --- 9. run without the flag keeps a stored 70, and creates a new row at 30 ---
tickets.add("repo9", 91, "queued at 70", priority=70, now=t(1))
with env_priority(None), Stubs():
    rc9a = flow3_cli.cmd_run(run_args("repo9", 91, root8), {}, lambda f: None)
    rc9b = flow3_cli.cmd_run(run_args("repo9", 92, root8), {}, lambda f: None)
r91, r92 = row("repo9", 91), row("repo9", 92)
h.test_result("9. run with no flag on a queued row at 70 leaves 70",
              rc9a == 0 and r91 is not None and r91["priority"] == 70, f"rc={rc9a}, row={r91}")
h.test_result("9. run with no flag on an issue with no row creates the row at 30",
              rc9b == 0 and r92 is not None and r92["priority"] == 30, f"rc={rc9b}, row={r92}")


# --- 10. the priority subcommand sets, never starts ---
def main_out(argv):
    out, err = io.StringIO(), io.StringIO()
    launched: list = []
    saved = (flow3_cli._detach, flow3_cli._drive)
    flow3_cli._detach = lambda *a, **k: launched.append(a) or 0  # type: ignore[assignment]
    flow3_cli._drive = lambda *a, **k: launched.append(a) or 0  # type: ignore[assignment]
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = flow3_cli.main(argv)
            except SystemExit as exc:
                rc = exc.code
    finally:
        flow3_cli._detach, flow3_cli._drive = saved  # type: ignore[assignment]
    return rc, out.getvalue(), err.getvalue(), launched


tickets.add("repo10", 101, "existing", now=t(1))
before10 = flow_dirs("repo10")
rc10, out10, err10, launched10 = main_out(["priority", "101", "55", "--repo", "repo10"])
h.test_result("10. priority N 55 on an existing row exits 0 and sets 55",
              rc10 == 0 and row("repo10", 101)["priority"] == 55, f"rc={rc10}, out={out10!r}, err={err10!r}")
h.test_result("10. its output line names #N, 55 and the repo key",
              "#101" in out10 and "55" in out10 and "repo10" in out10, repr(out10))
h.test_result("10. it creates no flow dir and starts no driver",
              flow_dirs("repo10") == before10 and launched10 == [], f"dirs={flow_dirs('repo10')}, launched={launched10}")
rc10b, out10b, err10b, _ = main_out(["priority", "101", "high", "--repo", "repo10"])
h.test_result("10. priority N high sets 65", rc10b == 0 and row("repo10", 101)["priority"] == 65,
              f"rc={rc10b}, err={err10b!r}")
rc10c, out10c, err10c, launched10c = main_out(["priority", "102", "55", "--repo", "repo10"])
h.test_result("10. with neither a row nor a flow dir it exits 1 and suggests `flow3 run N --priority 55`",
              rc10c == 1 and "flow3 run 102 --priority 55" in (out10c + err10c) and row("repo10", 102) is None
              and launched10c == [], f"rc={rc10c}, out={out10c!r}, err={err10c!r}")
tickets.add("repo10", 103, "to remove", now=t(2))
tickets.remove("repo10", 103)
rc10d, out10d, err10d, _ = main_out(["priority", "103", "55", "--repo", "repo10"])
h.test_result("10. on a removed row the output says removed", "removed" in (out10d + err10d),
              f"rc={rc10d}, out={out10d!r}, err={err10d!r}")

# --- 11. the runner reads FLOW3_PRIORITY as a number and bands it ---
cases = [("100", "urgent"), ("urgent", "urgent"), ("70", "high"), ("30", "normal"), ("0", "low"), ("", "normal"),
         (None, "normal")]
got11 = []
for value, _want in cases:
    with env_priority(value):
        got11.append(runner.current_priority())
h.test_result("11. FLOW3_PRIORITY 100/urgent/70/30/0/''/unset gives urgent/urgent/high/normal/low/normal/normal",
              got11 == [w for _, w in cases], str(got11))

waiters = runner._waiters_dir()
with env_priority("70"):
    token = runner._register_waiter(runner.current_priority(), time.time(), 1)
    try:
        own = json.loads((waiters / ("%d.json" % os.getpid())).read_text())
    finally:
        if token is not None:
            runner._unregister_waiter(token)
h.test_result("11. a waiter file written by this code holds a band name", own.get("priority") == "high", str(own))

other_pid = os.getppid()  # a live process that is not this one
waiters.mkdir(parents=True, exist_ok=True)
(waiters / ("%d.json" % other_pid)).write_text(json.dumps({"priority": "urgent", "arrival": time.time(), "slots": 1}))
try:
    with env_priority("65"):
        allowed = runner.may_take_slot(runner.current_priority(), time.time() - 1.0, os.getpid())
finally:
    (waiters / ("%d.json" % other_pid)).unlink(missing_ok=True)
h.test_result("11. a waiter file holding 'urgent' outranks a new waiter with FLOW3_PRIORITY=65", allowed is False)

h.summarize_and_exit()
