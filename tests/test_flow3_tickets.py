#!/usr/bin/env python3
"""Tests for scripts/flow3/tickets.py: the per-repo ticket registry flow3 owns.

Covers registry creation, flow3/Tower/backfill sourcing, priority handling, locking, backfill,
and legacy migration. All tests set FLOW3_HOME and TOWER_HOME to temp directories and restore env.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import fcntl
import io
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-tickets-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import orchestrator as tower_orch  # noqa: E402

h = Harness("flow3 tickets registry")


def t(n: int) -> str:
    """A fixed, increasing timestamp: n minutes into a fake day."""
    return "2026-01-01T%02d:%02d:00+00:00" % (n // 60, n % 60)


def now_iso() -> str:
    """Current time in ISO format."""
    return datetime.now(timezone.utc).isoformat()


def ticket_at(repo: str, issue: int):
    """Find the ticket row for issue in repo, or None."""
    return next((tk for tk in tickets.load(repo) if tk["issue"] == issue), None)


class TickGateway:
    """The smallest gateway an Orchestrator tick needs: records every launch, fails nothing."""

    def __init__(self) -> None:
        self.launched: list = []

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        self.launched.append(issue)
        return {"argv": ["python3", "-m", "scripts.flow3", "run"], "exit": 0, "stdout": "",
                "stderr": "", "dry_run": False}


TICK_NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


# --- Test 1: /flow3 run creates a row ---
root = TMP / "root1"
root.mkdir()
flow1 = FlowDir.create("repo1", 7, "Fix it", root)
loaded = tickets.load("repo1")
h.test_result(
    "Test 1: /flow3 run creates a row",
    len(loaded) == 1 and loaded[0]["issue"] == 7 and loaded[0]["state"] == "launched"
    and loaded[0]["source"] == "flow3" and loaded[0]["priority"] == 30
    and "epic" not in loaded[0] and loaded[0]["requires"] == [],
    str(loaded[0]) if loaded else "no rows"
)

# --- Test 2: Tower add then launch leaves one row ---
root2 = TMP / "root2"
root2.mkdir()
tk_add = tickets.add("repo2", 8, "T", "high", [], now=t(1))
flow2 = FlowDir.create("repo2", 8, "T", root2)
tk_launched = tickets.mark_launched("repo2", 8, datetime(2026, 1, 1, tzinfo=timezone.utc))
loaded2 = tickets.load("repo2")
h.test_result(
    "Test 2: Tower add then launch leaves one row",
    len(loaded2) == 1 and loaded2[0]["issue"] == 8 and loaded2[0]["source"] == "tower"
    and loaded2[0]["state"] == "launched" and loaded2[0]["priority"] == 65
    and "epic" not in loaded2[0] and loaded2[0]["launched_at"] is not None,
    str(loaded2[0]) if loaded2 else "no rows"
)

# --- Test 3: set_priority on a flow3-started ticket succeeds ---
root3 = TMP / "root3"
root3.mkdir()
flow3 = FlowDir.create("repo3", 9, "T", root3)
tk_prio = tickets.set_priority("repo3", 9, "urgent")
h.test_result(
    "Test 3: set_priority on a flow3-started ticket succeeds",
    tk_prio["priority"] == 100 and tk_prio["source"] == "flow3"
    and tickets.load("repo3")[0]["priority"] == 100,
    str(tk_prio)
)

# --- Test 4: A backfilled launched row is never picked by next_to_launch ---
bk_rows = [
    {"issue": 10, "state": "launched", "source": "backfill", "added": t(1), "title": "", "priority": "normal", "requires": [], "epic": None},  # noqa: E501
    {"issue": 11, "state": "queued", "source": "backfill", "added": t(2), "title": "", "priority": "normal", "requires": [], "epic": None},  # noqa: E501
    {"issue": 12, "state": "queued", "source": "flow3", "added": t(3), "title": "", "priority": "normal", "requires": [], "epic": None},  # noqa: E501
]
result = tickets.next_to_launch(bk_rows, [], 10)
h.test_result(
    "Test 4: backfilled/flow3 launched rows never picked by next_to_launch",
    result["launch"] == [],
    str(result)
)

# --- Test 5: An abandoned flow3 flow is not requeued ---
root5 = TMP / "root5"
root5.mkdir()
# Create a flow3-sourced row via ensure
tk_add5 = tickets.ensure("repo5", 11, "T", state="launched", source="flow3", lock_retries=5)
# No flow dir for 11 - it's "abandoned"
loaded5 = tickets.load("repo5")
row5 = next((r for r in loaded5 if r["issue"] == 11), None)

try:
    tickets.requeue("repo5", 11)
    requeue_raised = False
except ValueError as e:
    requeue_raised = "not queued by Tower" in str(e)
except Exception:  # noqa: BLE001
    requeue_raised = False

h.test_result(
    "Test 5: abandoned flow3 flow cannot be requeued",
    requeue_raised and row5 and row5["state"] == "launched" and "attempts" not in row5,
    f"requeue_raised={requeue_raised}, row={row5}"
)

# The orchestrator never treats it as a failed launch either: no grace, no retry, no relaunch.
# A launched_at well past the grace makes the Tower-only source filter the only thing that keeps
# the grace check off this row.
STALE = (TICK_NOW - timedelta(hours=1)).isoformat()
tickets.set_state("repo5", 11, "launched", launched_at=STALE)
gw5 = TickGateway()
orch5 = tower_orch.Orchestrator("repo5", str(root5), gw5, {"max_running": 1})
orch5.tick(TICK_NOW)
orch5.tick(TICK_NOW + timedelta(seconds=tower_orch.LAUNCH_GRACE_SECS + 60))
orch5.tick(TICK_NOW + timedelta(hours=2))
row5_after = ticket_at("repo5", 11)
h.test_result(
    "Test 5b: ticks past the launch grace leave an abandoned flow3 row launched and unlaunched",
    gw5.launched == [] and row5_after is not None and row5_after["state"] == "launched"
    and row5_after["source"] == "flow3" and row5_after.get("launched_at") == STALE
    and "attempts" not in row5_after and "last_error" not in row5_after,
    f"launched={gw5.launched}, row={row5_after}"
)

# --- Test 6: The upsert creates a row from a flow dir ---
# Note: FlowDir.create already creates a flow3 row. To test creating from a flow dir
# (without a preexisting row), we create the flow dir, then manually remove its row from registry.
root6 = TMP / "root6"
root6.mkdir()
flow6a = FlowDir.create("repo6a", 12, "T", root6)
# Now manually remove the row from the registry so set_priority has to find it via the flow dir
repo6a_home = Path(os.environ["FLOW3_HOME"]) / "repo6a"
tickets_file = repo6a_home / "tickets.json"
if tickets_file.exists():
    rows = json.loads(tickets_file.read_text())
    rows = [r for r in rows if r["issue"] != 12]
    tickets_file.write_text(json.dumps(rows))

# Now set_priority should find the flow dir and create a backfill row
tk_back = tickets.set_priority("repo6a", 12, "high")
h.test_result(
    "Test 6a: set_priority creates backfill row from flow dir",
    tk_back["source"] == "backfill" and tk_back["priority"] == 65 and tk_back["state"] == "launched",
    str(tk_back)
)

# set_priority on missing flow and no row should raise KeyError
root6b = TMP / "root6b"
root6b.mkdir()
try:
    tickets.set_priority("repo6b", 13, "high")
    missing_raised = False
except KeyError:
    missing_raised = True
except Exception:  # noqa: BLE001
    missing_raised = False

h.test_result(
    "Test 6b: set_priority on missing flow and no row raises KeyError",
    missing_raised,
    "KeyError not raised"
)

# --- Test 7: Reactivation (Q6) ---
root7 = TMP / "root7"
root7.mkdir()
for state_before in ("queued", "launch_failed", "removed", "done"):
    # Create a row with specific starting state
    repo_name = f"repo7_{state_before}"
    tk = tickets.add(repo_name, 14, "T", priority="low", requires=[3], now=t(1))
    tickets.launch_failed(repo_name, 14, "error", datetime.now(timezone.utc))
    if state_before == "removed":
        tickets.remove(repo_name, 14)
    elif state_before == "launch_failed":
        for _ in range(tickets.MAX_LAUNCH_ATTEMPTS - 1):
            tickets.launch_failed(repo_name, 14, "error", datetime.now(timezone.utc))
    elif state_before == "done":
        tickets.set_state(repo_name, 14, "done")
    elif state_before == "queued":
        pass  # already queued
    before7 = ticket_at(repo_name, 14)
    h.test_result(
        f"Test 7: precondition: the row is {state_before} before ensure",
        before7 is not None and before7["state"] == state_before,
        str(before7)
    )

    # Now call ensure with state="launched"
    tk_reactivated = tickets.ensure(
        repo_name, 14, "T", state="launched", source="flow3", lock_retries=5
    )

    # Check it has reactivated fields reset
    reactivated_ok = (
        tk_reactivated["state"] == "launched" and
        tk_reactivated.get("attempts", 0) == 0 and
        tk_reactivated.get("last_error") is None and
        tk_reactivated.get("next_attempt_at") is None and
        tk_reactivated["source"] == "tower" and  # source unchanged
        tk_reactivated["priority"] == 10 and  # priority unchanged
        tk_reactivated["requires"] == [3]  # requires unchanged
    )
    h.test_result(
        f"Test 7: Reactivation from {state_before}",
        reactivated_ok,
        str(tk_reactivated)
    )

# ensure on a row already launched changes nothing. Seeded through the real path: one failed launch,
# then a real launch, so attempts, last_error and launched_at are all set.
tickets.add("repo7_launched", 14, "T", priority="low", now=t(1))
tickets.launch_failed("repo7_launched", 14, "first try failed", TICK_NOW)
tickets.mark_launched("repo7_launched", 14, TICK_NOW + timedelta(minutes=1))
seeded7 = ticket_at("repo7_launched", 14)
bytes7 = (Path(os.environ["FLOW3_HOME"]) / "repo7_launched" / "tickets.json").read_bytes()
tk7_launched = tickets.ensure(
    "repo7_launched", 14, "T", state="launched", source="flow3", lock_retries=5
)
h.test_result(
    "Test 7: ensure on already-launched row changes nothing",
    tk7_launched.get("attempts", 0) == 1 and tk7_launched.get("last_error") == "first try failed"
    and seeded7 is not None and seeded7["state"] == "launched" and tk7_launched == seeded7
    and tk7_launched["source"] == "tower" and tk7_launched["launched_at"] == seeded7["launched_at"]
    and (Path(os.environ["FLOW3_HOME"]) / "repo7_launched" / "tickets.json").read_bytes() == bytes7,
    f"seeded={seeded7}, after={tk7_launched}"
)

# --- Test 8: add adopts a non-Tower row (amended: flow3 row adopts, tower row raises) ---
root8 = TMP / "root8"
root8.mkdir()
FlowDir.create("repo8", 15, "Started from a terminal", root8)  # flow3 source by default
adopted8 = tickets.add("repo8", 15, "Tower title", "high", [14], now=t(1))
rows8 = [r for r in tickets.load("repo8") if r["issue"] == 15]
h.test_result(
    "Test 8a: tower add on a flow3-started issue adopts the row (one row, flow3, launched, Tower's fields)",
    len(rows8) == 1 and rows8[0]["source"] == "flow3" and rows8[0]["state"] == "launched"
    and rows8[0]["priority"] == 65 and rows8[0]["requires"] == [14]
    and rows8[0]["title"] == "Started from a terminal" and adopted8["issue"] == 15,
    str(rows8)
)

# add on a tower row (not removed) should raise
root8b = TMP / "root8b"
root8b.mkdir()
tk_tower = tickets.add("repo8b", 16, "T", now=t(1))
try:
    tickets.add("repo8b", 16, "T2", priority="high", requires=[], now=t(2))
    add_tower_raised = False
except ValueError as e:
    add_tower_raised = "already recorded" in str(e)
except Exception:  # noqa: BLE001
    add_tower_raised = False

h.test_result(
    "Test 8b: add on a tower row (not removed) raises ValueError and keeps one row",
    add_tower_raised and [r["title"] for r in tickets.load("repo8b") if r["issue"] == 16] == ["T"],
    str(tickets.load("repo8b"))
)

# add on a removed row should replace it
tk_removed = tickets.add("repo8b", 17, "T", now=t(1))
tickets.remove("repo8b", 17)
tk_add_removed = tickets.add("repo8b", 17, "T2", priority="high", requires=[], now=t(2))
rows8c = [r for r in tickets.load("repo8b") if r["issue"] == 17]
h.test_result(
    "Test 8c: add on a removed row replaces it",
    tk_add_removed["state"] == "queued" and tk_add_removed["source"] == "tower"
    and tk_add_removed["title"] == "T2" and tk_add_removed["priority"] == 65
    and tk_add_removed["added"] == t(2)
    and len(rows8c) == 1 and rows8c[0] == tk_add_removed,
    str(rows8c)
)

# --- Test 9: Reads never create directories ---
# load a repo that doesn't exist
loaded_ghost = tickets.load("ghost")
h.test_result(
    "Test 9b: load on missing repo returns empty",
    loaded_ghost == [],
    str(loaded_ghost)
)

# Check no directory was created
h.test_result(
    "Test 9c: load never creates the repo directory",
    not (Path(os.environ["FLOW3_HOME"]) / "ghost").exists(),
    "ghost dir was created"
)

# priority_of on missing repo
prio_missing = tickets.priority_of("ghost2", 1)
h.test_result(
    "Test 9d: priority_of on missing repo returns 30",
    prio_missing == 30 and not (Path(os.environ["FLOW3_HOME"]) / "ghost2").exists(),
    f"prio={prio_missing}, dir exists={(Path(os.environ['FLOW3_HOME']) / 'ghost2').exists()}"  # noqa: F606
)

# --- Test 10: Mutations refuse a corrupt file ---
root10 = TMP / "root10"
root10.mkdir()
repo_home = Path(os.environ["FLOW3_HOME"]) / "repo10"
repo_home.mkdir(parents=True)
corrupt_file = repo_home / "tickets.json"
corrupt_file.write_text("not json at all")

# load is tolerant
loaded_corrupt = tickets.load("repo10")
h.test_result(
    "Test 10a: load is tolerant of corrupt JSON",
    loaded_corrupt == [],
    str(loaded_corrupt)
)

# set_priority should refuse
try:
    tickets.set_priority("repo10", 1, "high")
    corrupt_refused = False
except tickets.RegistryCorrupt:
    corrupt_refused = True
except Exception:  # noqa: BLE001
    corrupt_refused = False

h.test_result(
    "Test 10b: set_priority refuses corrupt file",
    corrupt_refused,
    "RegistryCorrupt not raised"
)

# File bytes should be unchanged
h.test_result(
    "Test 10c: corrupt file is not overwritten",
    corrupt_file.read_text() == "not json at all",
    "file was changed"
)

# --- Test 11: Registry lock is bounded in FlowDir.create (Q2) ---
root11 = TMP / "root11"
root11.mkdir()
repo_home11 = Path(os.environ["FLOW3_HOME"]) / "repo11"
repo_home11.mkdir(parents=True)
lock_path = repo_home11 / "tickets.lock"

# Hold an exclusive lock in a background thread
lock_fd = None
lock_held = threading.Event()
lock_release = threading.Event()

def hold_lock():
    global lock_fd
    lock_fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC)
    fcntl.flock(lock_fd, fcntl.LOCK_EX)
    lock_held.set()
    lock_release.wait()
    fcntl.flock(lock_fd, fcntl.LOCK_UN)
    os.close(lock_fd)

locker = threading.Thread(target=hold_lock, daemon=True)
locker.start()
lock_held.wait(timeout=5)

# Capture stderr while creating flow
old_stderr = sys.stderr
err_capture = io.StringIO()

start_time = time.time()
try:
    sys.stderr = err_capture
    flow11 = FlowDir.create("repo11", 16, "T", root11)
    elapsed = time.time() - start_time
finally:
    sys.stderr = old_stderr
    lock_release.set()

stderr_output = err_capture.getvalue()

h.test_result(
    "Test 11a: FlowDir.create returns within 2 seconds while locked",
    elapsed < 2.0,
    f"elapsed={elapsed}"
)

h.test_result(
    "Test 11b: Flow dir and state.json created despite lock",
    flow11.path.exists() and (flow11.path / "state.json").exists(),
    f"flow path exists: {flow11.path.exists()}"
)

h.test_result(
    "Test 11c: stderr warns about registry being busy",
    "was not added to the ticket registry" in stderr_output,
    stderr_output
)

h.test_result(
    "Test 11d: No row was created while locked",
    ticket_at("repo11", 16) is None,
    str(ticket_at("repo11", 16))
)

# After lock is released, set_priority creates the row
tk11 = tickets.set_priority("repo11", 16, "high")
h.test_result(
    "Test 11e: set_priority creates row after lock released",
    ticket_at("repo11", 16) is not None and ticket_at("repo11", 16)["priority"] == 65,
    str(ticket_at("repo11", 16))
)

# --- Test 12: Backfill ---
root12 = TMP / "root12"
root12.mkdir()

# Create flow dirs with status
flow_dir_done = FlowDir.create("repo12", 21, "Done", root12)
flow_dir_done.set_flow_state(FlowState(stage="done", status="done"))

flow_dir_running = FlowDir.create("repo12", 22, "Running", root12)
flow_dir_running.set_flow_state(FlowState(stage="implement", status="running"))

# Remove the auto-registered rows so backfill can re-import from flow dirs
repo12_home = Path(os.environ["FLOW3_HOME"]) / "repo12"
tickets_file = repo12_home / "tickets.json"
if tickets_file.exists():
    rows = json.loads(tickets_file.read_text())
    rows = [r for r in rows if r["issue"] not in (21, 22)]
    tickets_file.write_text(json.dumps(rows))

# Legacy rows to import
legacy = [
    {"issue": 20, "priority": "high", "state": "queued", "title": "Legacy"},
]

result = tickets.backfill("repo12", legacy)

# Check result
loaded12 = tickets.load("repo12")
row20 = next((r for r in loaded12 if r["issue"] == 20), None)
row21 = next((r for r in loaded12 if r["issue"] == 21), None)
row22 = next((r for r in loaded12 if r["issue"] == 22), None)

h.test_result(
    "Test 12a: Backfill imports legacy row with tower source",
    row20 is not None and row20["source"] == "tower" and row20["priority"] == 65,
    str(row20)
)

h.test_result(
    "Test 12b: Backfill marks flow dir as done with backfill source",
    row21 is not None and row21["state"] == "done" and row21["source"] == "backfill",
    str(row21)
)

h.test_result(
    "Test 12c: Backfill marks running flow dir as launched with backfill source",
    row22 is not None and row22["state"] == "launched" and row22["source"] == "backfill",
    str(row22)
)

h.test_result(
    "Test 12d: Backfill result includes imported and backfilled issues",
    result["imported"] == [20] and 21 in result["backfilled"] and 22 in result["backfilled"],
    str(result)
)

# Second backfill should be idempotent
result2 = tickets.backfill("repo12", legacy)
h.test_result(
    "Test 12e: Second backfill is idempotent (file unchanged)",
    result2 == {"imported": [], "skipped": [20], "merged": [], "invalid": [], "backfilled": [], "failed": []}
    and len(tickets.load("repo12")) == 3,
    str(result2)
)

# --- Test 13: Legacy migration at acquire (Q5) ---
root13 = TMP / "root13"
root13.mkdir()
tower_home = Path(os.environ["TOWER_HOME"])
tower_home.mkdir(parents=True, exist_ok=True)
tower_repo_home = tower_home / "repo13"
tower_repo_home.mkdir(parents=True)
legacy_file = tower_repo_home / "tickets.json"
legacy_file.write_text(json.dumps([{"issue": 50, "priority": "low", "state": "queued"}]))

make_flow13 = FlowDir.create("repo13", 51, "Running", root13)
make_flow13.set_flow_state(FlowState(stage="implement", status="running"))
orch13 = tower_orch.Orchestrator("repo13", str(root13), TickGateway(), {})
orch13.acquire()
try:
    row50 = ticket_at("repo13", 50)
    row51 = ticket_at("repo13", 51)
    h.test_result(
        "Test 13a: acquire imports the legacy Tower row into the flow3 registry",
        row50 is not None and row50["source"] == "tower" and row50["priority"] == 10
        and row50["state"] == "queued",
        str(row50)
    )
    h.test_result(
        "Test 13b: acquire renames the legacy file to tickets.json.migrated",
        not legacy_file.exists() and (tower_repo_home / "tickets.json.migrated").exists(),
        str(sorted(p.name for p in tower_repo_home.iterdir()))
    )
    h.test_result(
        "Test 13c: the flow3-started flow keeps its flow3 row through the migration",
        row51 is not None and row51["source"] == "flow3" and row51["state"] == "launched",
        str(row51)
    )
finally:
    orch13.release()

# A second acquire is a no-op on the registry.
before13 = tickets.load("repo13")
orch13b = tower_orch.Orchestrator("repo13", str(root13), TickGateway(), {})
orch13b.acquire()
orch13b.release()
h.test_result(
    "Test 13d: a second acquire leaves the registry unchanged",
    tickets.load("repo13") == before13,
    str(tickets.load("repo13"))
)

# A corrupt legacy file is not imported and not renamed; flows are still backfilled.
root13c = TMP / "root13c"
root13c.mkdir()
corrupt_home = tower_home / "repo13c"
corrupt_home.mkdir(parents=True)
corrupt_file = corrupt_home / "tickets.json"
corrupt_file.write_text("{not json")
flow13c = FlowDir.create("repo13c", 52, "Running", root13c)
flow13c.set_flow_state(FlowState(stage="implement", status="running"))
reg13c = Path(os.environ["FLOW3_HOME"]) / "repo13c" / "tickets.json"
reg13c.write_text("[]")
orch13c = tower_orch.Orchestrator("repo13c", str(root13c), TickGateway(), {})
orch13c.acquire()
orch13c.release()
row52 = ticket_at("repo13c", 52)
h.test_result(
    "Test 13e: a corrupt legacy file stays in place and flows are still backfilled",
    corrupt_file.exists() and not (corrupt_home / "tickets.json.migrated").exists()
    and row52 is not None and row52["source"] == "backfill" and row52["state"] == "launched",
    f"row52={row52}, files={sorted(p.name for p in corrupt_home.iterdir())}"
)

# --- Test 14: unseen is Tower-only (Q7): a backfilled launched row is never picked ---
root14 = TMP / "root14"
root14.mkdir()
reg14 = Path(os.environ["FLOW3_HOME"]) / "repo14"
reg14.mkdir(parents=True)
(reg14 / "tickets.json").write_text(json.dumps([
    {"issue": 30, "state": "launched", "source": "backfill", "added": t(1), "launched_at": STALE,
     "title": "", "priority": "urgent", "requires": [], "epic": None},
    {"issue": 32, "state": "launched", "source": "flow3", "added": t(2), "launched_at": STALE,
     "title": "", "priority": "urgent", "requires": [], "epic": None},
    {"issue": 31, "state": "queued", "source": "tower", "added": t(3),
     "title": "", "priority": "normal", "requires": [], "epic": None},
]))
gw14 = TickGateway()
orch14 = tower_orch.Orchestrator("repo14", str(root14), gw14, {"max_running": 1})
orch14.tick(TICK_NOW)
orch14.tick(TICK_NOW + timedelta(seconds=tower_orch.LAUNCH_GRACE_SECS + 60))
row30, row32 = ticket_at("repo14", 30), ticket_at("repo14", 32)
h.test_result(
    "Test 14: tick launches the Tower-queued ticket and never picks backfill or flow3 rows",
    gw14.launched == [31]
    and row30 is not None and row30["state"] == "launched" and "attempts" not in row30
    and row32 is not None and row32["state"] == "launched" and "attempts" not in row32,
    f"launched={gw14.launched}, row30={row30}, row32={row32}"
)

# --- Test 15: Concurrent writers leave one row with both writes merged ---
# Issue 40 has a live flow dir (its own row removed), so either order ends launched with Tower's
# priority: flow3 first, then Tower adopts; Tower first, then flow3 reactivates.
root15 = TMP / "root15"
root15.mkdir()
FlowDir.create("repo15", 40, "T", root15).set_flow_state(FlowState(stage="implement", status="running"))
reg15 = Path(os.environ["FLOW3_HOME"]) / "repo15" / "tickets.json"
reg15.write_text("[]")
concurrent_error = None
results15 = []
lock15_held = threading.Event()
lock15_release = threading.Event()


def hold_lock15():
    fd = os.open(str(reg15.parent / "tickets.lock"), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC)
    fcntl.flock(fd, fcntl.LOCK_EX)
    lock15_held.set()
    lock15_release.wait()
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)


def concurrent_writer_a():
    global concurrent_error
    try:
        tk = tickets.ensure("repo15", 40, "T", state="launched", source="flow3", lock_retries=200)
        results15.append(("a", tk))
    except Exception as e:  # noqa: BLE001
        concurrent_error = e


def concurrent_writer_b():
    global concurrent_error
    try:
        tk = tickets.add("repo15", 40, "T", "high", [], now=t(1))
        results15.append(("b", tk))
    except Exception as e:  # noqa: BLE001
        concurrent_error = e


holder15 = threading.Thread(target=hold_lock15, daemon=True)
holder15.start()
lock15_held.wait(timeout=5)
t1 = threading.Thread(target=concurrent_writer_a)
t2 = threading.Thread(target=concurrent_writer_b)
t1.start()
t2.start()
time.sleep(0.2)  # both writers are now waiting on the held lock
lock15_release.set()
t1.join()
t2.join()
holder15.join(timeout=5)

loaded15 = tickets.load("repo15")
h.test_result(
    "Test 15: Concurrent writers leave exactly one row",
    len(loaded15) == 1 and concurrent_error is None,
    f"error={concurrent_error}, rows={len(loaded15)}, loaded={loaded15}"
)
h.test_result(
    "Test 15b: both concurrent writes land: the row is launched with Tower's priority",
    len(loaded15) == 1 and loaded15[0]["state"] == "launched" and loaded15[0]["priority"] == 65
    and len(results15) == 2,
    f"rows={loaded15}, results={results15}"
)

# --- Test 16: Per-flow priority (Q1) ---
root16 = TMP / "root16"
root16.mkdir()
# This test verifies the _flow_priority context manager exists and works
# Create two flows with different priorities
flow16a = FlowDir.create("repo16", 50, "High prio", root16)
flow16b = FlowDir.create("repo16", 51, "Low prio", root16)
tickets.set_priority("repo16", 50, "high")
tickets.set_priority("repo16", 51, "low")

# Check that priority_of reads the right values
prio50 = tickets.priority_of("repo16", 50)
prio51 = tickets.priority_of("repo16", 51)
h.test_result(
    "Test 16a: priority_of reads from registry",
    prio50 == 65 and prio51 == 10,
    f"prio50={prio50}, prio51={prio51}"
)

from scripts.flow3 import cli as flow3_cli  # noqa: E402

os.environ.pop("FLOW3_PRIORITY", None)
with flow3_cli._flow_priority(flow16a):
    inside16 = os.environ.get("FLOW3_PRIORITY")
after16 = os.environ.get("FLOW3_PRIORITY")
h.test_result(
    "Test 16b: _flow_priority sets the row's priority for the run and removes it after",
    inside16 == "65" and after16 is None,
    f"inside={inside16}, after={after16}"
)

os.environ["FLOW3_PRIORITY"] = "urgent"
with flow3_cli._flow_priority(flow16b):
    inside16c = os.environ.get("FLOW3_PRIORITY")
after16c = os.environ.get("FLOW3_PRIORITY")
os.environ.pop("FLOW3_PRIORITY", None)
h.test_result(
    "Test 16c: an explicit FLOW3_PRIORITY wins over the row and is left as it was",
    inside16c == "urgent" and after16c == "urgent",
    f"inside={inside16c}, after={after16c}"
)

# The detached child inherits the row priority through the environment.
seen16: list = []
real_detach = flow3_cli._detach
flow3_cli._detach = lambda flow, extra: seen16.append(os.environ.get("FLOW3_PRIORITY")) or 0  # type: ignore[assignment]
try:
    from scripts.flow3.types import Event  # noqa: E402
    rc16 = flow3_cli._drive(flow16b, Event(kind="resume"), True, {}, lambda f: None)
finally:
    flow3_cli._detach = real_detach  # type: ignore[assignment]
h.test_result(
    "Test 16d: a detached drive launches with the row's priority in the environment",
    rc16 == 0 and seen16 == ["10"] and os.environ.get("FLOW3_PRIORITY") is None,
    f"rc={rc16}, seen={seen16}"
)

# A registry that cannot be read leaves the environment untouched.
real_prio_of = tickets.priority_of
tickets.priority_of = lambda repo, issue: (_ for _ in ()).throw(RuntimeError("unreadable"))  # type: ignore[assignment]
try:
    with flow3_cli._flow_priority(flow16a):
        inside16e = os.environ.get("FLOW3_PRIORITY")
finally:
    tickets.priority_of = real_prio_of  # type: ignore[assignment]
h.test_result(
    "Test 16e: a failed registry lookup leaves FLOW3_PRIORITY unset",
    inside16e is None and os.environ.get("FLOW3_PRIORITY") is None,
    f"inside={inside16e}"
)

# --- Test 17: an error raised inside the non-blocking lock is not retried and frees the lock ---
try:
    with tickets._locked("repo19", 2):
        raise OSError("body failed")
    body19 = "no error"
except OSError as e:
    body19 = str(e)
except Exception as e:  # noqa: BLE001
    body19 = repr(e)
try:
    with tickets._locked("repo19", 0):
        relock19 = True
except Exception:  # noqa: BLE001
    relock19 = False
h.test_result(
    "Test 17: a body OSError propagates as itself and the lock is released",
    body19 == "body failed" and relock19,
    f"body={body19}, relock={relock19}"
)

# --- Test 18: The re-export is the same module surface ---
from scripts.tower import tickets as tower_tickets  # noqa: E402

h.test_result(
    "Test 18a: tower.tickets.ensure is flow3.tickets.ensure",
    tower_tickets.ensure is tickets.ensure,
    "not the same"
)

h.test_result(
    "Test 18b: tower.tickets.load is flow3.tickets.load",
    tower_tickets.load is tickets.load,
    "not the same"
)

h.test_result(
    "Test 18c: tower.tickets.add is flow3.tickets.add",
    tower_tickets.add is tickets.add,
    "not the same"
)

h.test_result(
    "Test 18d: tower.tickets.next_to_launch is flow3.tickets.next_to_launch",
    tower_tickets.next_to_launch is tickets.next_to_launch,
    "not the same"
)

h.test_result(
    "Test 18e: tower.tickets.source_of is flow3.tickets.source_of",
    tower_tickets.source_of is tickets.source_of,
    "not the same"
)


# --- Test 19: tower add after an abandoned or finished flow3 run (N1) ---
# Abandoned: the flow3 row has no flow dir behind it, so add replaces it with a Tower queued row
# that next_to_launch picks.
tickets.ensure("repo19", 60, "Started then abandoned", state="launched", source="flow3", now=t(1))
added19 = tickets.add("repo19", 60, "Tower title", "high", [], now=t(2))
rows19 = tickets.load("repo19")
pick19 = tickets.next_to_launch(rows19, [], 1)
h.test_result(
    "Test 19a: add on an abandoned flow3 row queues a fresh Tower row that next_to_launch picks",
    len(rows19) == 1 and rows19[0] == added19 and added19["source"] == "tower" and added19["state"] == "queued"
    and added19["title"] == "Tower title" and added19["priority"] == 65 and added19["added"] == t(2)
    and [tk["issue"] for tk in pick19["launch"]] == [60],
    f"rows={rows19}, pick={pick19}"
)

# A re-add with no priority keeps the number the abandoned ticket already had.
tickets.ensure("repo19b", 60, "Started then abandoned", state="launched", source="flow3", priority=80, now=t(1))
readded19 = tickets.add("repo19b", 60, "Tower title", None, [], now=t(2))
h.test_result(
    "Test 19c: a re-add with no priority keeps the abandoned ticket's priority",
    readded19["source"] == "tower" and readded19["priority"] == 80,
    str(readded19)
)

# Finished: a done flow is refused loudly and the row is left as it was.
root19 = TMP / "root19"
root19.mkdir()
FlowDir.create("repo19", 61, "Finished", root19).set_flow_state(FlowState(stage="done", status="done"))
before19 = ticket_at("repo19", 61)
try:
    tickets.add("repo19", 61, "Again", now=t(3))
    done19 = "no error"
except ValueError as e:
    done19 = str(e)
h.test_result(
    "Test 19b: add on an issue whose flow is done raises 'already done' and changes nothing",
    done19 == "issue 61 is already done" and ticket_at("repo19", 61) == before19,
    f"error={done19}, row={ticket_at('repo19', 61)}"
)

# --- Test 20: a Tower row reactivated by a flow3 run gets launched_at, so a stranded one frees its slot ---
tickets.add("repo20", 62, "Queued then run by hand", now=t(1))
tickets.add("repo20", 63, "Next in line", now=t(2))
stale20 = (TICK_NOW - timedelta(seconds=tower_orch.LAUNCH_GRACE_SECS + 60)).isoformat()
re20 = tickets.ensure("repo20", 62, "Queued then run by hand", state="launched", source="flow3", now=stale20)
h.test_result(
    "Test 20a: reactivating a Tower row records launched_at and keeps the Tower source",
    re20["state"] == "launched" and re20["source"] == "tower" and re20["launched_at"] == stale20,
    str(re20)
)
root20 = TMP / "root20"
root20.mkdir()
gw20 = TickGateway()
res20 = tower_orch.Orchestrator("repo20", str(root20), gw20, {"max_running": 1}).tick(TICK_NOW)
row62 = ticket_at("repo20", 62)
h.test_result(
    "Test 20b: a tick fails the stranded row past the grace and launches the next ticket in its slot",
    gw20.launched == [63] and [e["issue"] for e in res20["launch_errors"]] == [62]
    and row62 is not None and row62["state"] == "queued" and row62.get("attempts") == 1,
    f"launched={gw20.launched}, result={res20}, row62={row62}"
)

# --- Test 21: ensure keeps the source on other transitions and rejects illegal (state, source) pairs (N3) ---
tickets.add("repo21", 64, "T", now=t(1))
done21 = tickets.ensure("repo21", 64, "T", state="done", source="backfill")
h.test_result(
    "Test 21a: the fallback writes the state and keeps the Tower source",
    done21["state"] == "done" and done21["source"] == "tower" and len(tickets.load("repo21")) == 1,
    str(done21)
)
bad21 = []
for st, src in (("queued", "flow3"), ("launch_failed", "backfill"), ("removed", "flow3"), ("bogus", "tower"),
                ("done", "bogus")):
    try:
        tickets.ensure("repo21", 65, "T", state=st, source=src)
        bad21.append((st, src, "no error"))
    except ValueError:
        pass
h.test_result(
    "Test 21b: illegal (state, source) pairs raise ValueError and record nothing",
    bad21 == [] and ticket_at("repo21", 65) is None,
    f"accepted={bad21}"
)

# --- Test 22: backfill merges Tower intent onto a flow3 row, and skips malformed legacy rows ---
tickets.ensure("repo22", 66, "Registered during the upgrade", state="launched", source="flow3", now=t(1))
legacy22 = [
    {"issue": 66, "priority": "urgent", "state": "queued", "epic": "E9", "depends_on": [5], "title": "Legacy"},
    "not a row",
    {"issue": "67"},
    {"issue": True},
    {"issue": 68, "state": "bogus"},
    {"issue": 69, "priority": "whenever"},
    {"issue": 70, "depends_on": "1,2"},
    {"issue": 71, "title": "Fine"},
]
res22 = tickets.backfill("repo22", legacy22, flows=[])
row66 = ticket_at("repo22", 66)
row71 = ticket_at("repo22", 71)
h.test_result(
    "Test 22a: a legacy row colliding with a flow3 row merges Tower's fields and becomes a Tower row",
    res22["merged"] == [66] and row66 is not None and row66["source"] == "tower" and row66["state"] == "launched"
    and row66["priority"] == 100 and "epic" not in row66 and row66["requires"] == [5]
    and row66["title"] == "Registered during the upgrade" and bool(row66.get("launched_at")),
    f"result={res22}, row={row66}"
)
h.test_result(
    "Test 22b: malformed legacy rows are reported by position and the valid one is imported with defaults",
    res22["invalid"] == [1, 2, 3, 4, 6] and res22["imported"] == [69, 71]
    and row71 is not None and row71["source"] == "tower" and row71["state"] == "queued"
    and row71["priority"] == 30 and ticket_at("repo22", 69)["priority"] == 30
    and len(tickets.load("repo22")) == 3,
    f"result={res22}, rows={tickets.load('repo22')}"
)
res22b = tickets.backfill("repo22", legacy22, flows=[])
h.test_result(
    "Test 22c: a second backfill skips the merged row instead of merging again",
    res22b["merged"] == [] and sorted(res22b["skipped"]) == [66, 69, 71],
    str(res22b)
)

# --- Test 23: backfill takes injected flows, and reports an unreadable flow dir without aborting ---
res23 = tickets.backfill("repo23", flows=[tickets.FlowInfo(72, "done", "Injected", t(5))])
row72 = ticket_at("repo23", 72)
h.test_result(
    "Test 23a: injected flows are backfilled with their state, title and created stamp",
    res23["backfilled"] == [72] and row72 is not None and row72["state"] == "done"
    and row72["source"] == "backfill" and row72["title"] == "Injected" and row72["added"] == t(5),
    f"result={res23}, row={row72}"
)
root23 = TMP / "root23"
root23.mkdir()
FlowDir.create("repo23", 73, "Good", root23).set_flow_state(FlowState(stage="implement", status="running"))
bad_dir23 = Path(os.environ["FLOW3_HOME"]) / "repo23" / "74-broken"
bad_dir23.mkdir()
(bad_dir23 / "state.json").write_text("not json")
(Path(os.environ["FLOW3_HOME"]) / "repo23" / "75-no-state").mkdir()
reg23 = Path(os.environ["FLOW3_HOME"]) / "repo23" / "tickets.json"
reg23.write_text(json.dumps([r for r in json.loads(reg23.read_text()) if r["issue"] != 73]))
res23b = tickets.backfill("repo23")
h.test_result(
    "Test 23b: a broken flow dir is reported under failed, a dir without state.json is ignored, the rest backfill",
    res23b["failed"] == ["74-broken"] and res23b["backfilled"] == [73],
    str(res23b)
)

# --- Test 24: the non-blocking lock retries only a held lock; other OS errors propagate ---
lockdir24 = Path(os.environ["FLOW3_HOME"]) / "repo24" / "tickets.lock"
lockdir24.mkdir(parents=True)
try:
    with tickets._locked("repo24", 2):
        pass
    err24 = "no error"
except tickets.RegistryBusy:
    err24 = "RegistryBusy"
except OSError as e:
    err24 = type(e).__name__
h.test_result(
    "Test 24: a lock file that cannot be opened raises its OSError, not RegistryBusy",
    err24 not in ("no error", "RegistryBusy"),
    err24
)

# --- Test 25: repo names are validated as strictly as Tower's ---
bad25 = []
for name in ("a\\b", "a\x00b", "-x", "a/b", "..", "...", "a..b", ""):
    try:
        tickets.load(name)
        bad25.append(name)
    except ValueError:
        pass
h.test_result("Test 25: unsafe repo names raise ValueError", bad25 == [], repr(bad25))

# --- Test 26: registry writes ask for fsync ---
seen26: list = []
real_write26 = tickets.atomic_write_text
tickets.atomic_write_text = lambda path, text, **kw: (seen26.append(kw), real_write26(path, text, **kw))  # type: ignore[assignment]
try:
    tickets.add("repo26", 76, "T", now=t(1))
finally:
    tickets.atomic_write_text = real_write26  # type: ignore[assignment]
h.test_result("Test 26: _save writes with fsync=True", seen26 == [{"fsync": True}], str(seen26))

# --- Test 27: _flow_priority restores the environment when _run raises, and survives a flow without an issue ---
real_run27 = flow3_cli._run
seen27: list = []


def failing_run(flow, event, stages, build_ctx):
    seen27.append(os.environ.get("FLOW3_PRIORITY"))
    raise RuntimeError("stage blew up")


flow3_cli._run = failing_run  # type: ignore[assignment]
os.environ.pop("FLOW3_PRIORITY", None)
try:
    flow3_cli._drive(flow16a, Event(kind="resume"), False, {}, lambda f: None)
    raised27 = False
except RuntimeError:
    raised27 = True
finally:
    flow3_cli._run = real_run27  # type: ignore[assignment]
h.test_result(
    "Test 27a: _run sees the row's priority and the environment is restored when it raises",
    raised27 and seen27 == ["65"] and os.environ.get("FLOW3_PRIORITY") is None,
    f"raised={raised27}, seen={seen27}, after={os.environ.get('FLOW3_PRIORITY')}"
)


class NoIssueFlow:
    def get(self, key, default=None):
        return None


try:
    with flow3_cli._flow_priority(NoIssueFlow()):  # type: ignore[arg-type]
        inside27 = os.environ.get("FLOW3_PRIORITY")
    ok27 = True
except Exception:  # noqa: BLE001
    ok27, inside27 = False, "raised"
h.test_result(
    "Test 27b: a flow without an issue or repo runs with the environment unchanged",
    ok27 and inside27 is None and os.environ.get("FLOW3_PRIORITY") is None,
    f"ok={ok27}, inside={inside27}"
)

# --- Test 28: migration at acquire: dry run writes nothing, same file is left alone, no clobber ---
from scripts.tower.flow3cli import Gateway  # noqa: E402

root28 = TMP / "root28"
root28.mkdir()
legacy28 = tower_home / "repo28" / "tickets.json"
legacy28.parent.mkdir(parents=True)
legacy28.write_text(json.dumps([{"issue": 80, "priority": "low", "state": "queued"}]))
dry28 = tower_orch.Orchestrator("repo28", str(root28), Gateway(dry_run=True), {})
dry28.acquire()
dry28.release()
h.test_result(
    "Test 28a: a dry-run acquire creates nothing under $FLOW3_HOME and leaves the legacy file",
    not (Path(os.environ["FLOW3_HOME"]) / "repo28").exists() and legacy28.exists(),
    str(sorted(p.name for p in legacy28.parent.iterdir()))
)

(legacy28.parent / "tickets.json.migrated").write_text("earlier")
live28 = tower_orch.Orchestrator("repo28", str(root28), TickGateway(), {})
live28.acquire()
live28.release()
h.test_result(
    "Test 28b: a live acquire imports, and the rename never overwrites an earlier .migrated file",
    ticket_at("repo28", 80) is not None and not legacy28.exists()
    and (legacy28.parent / "tickets.json.migrated").read_text() == "earlier"
    and (legacy28.parent / "tickets.json.migrated.1").exists(),
    str(sorted(p.name for p in legacy28.parent.iterdir()))
)

# TOWER_HOME and FLOW3_HOME pointing at one directory: the registry is not imported into itself or renamed.
tickets.add("repo28s", 81, "T", now=t(1))
saved_tower_home = os.environ["TOWER_HOME"]
os.environ["TOWER_HOME"] = os.environ["FLOW3_HOME"]
try:
    root28s = TMP / "root28s"
    root28s.mkdir()
    same28 = tower_orch.Orchestrator("repo28s", str(root28s), TickGateway(), {})
    same28.acquire()
    same28.release()
finally:
    os.environ["TOWER_HOME"] = saved_tower_home
reg28s = Path(os.environ["FLOW3_HOME"]) / "repo28s"
h.test_result(
    "Test 28c: when the legacy path is the live registry, it is neither renamed nor changed",
    (reg28s / "tickets.json").exists() and not (reg28s / "tickets.json.migrated").exists()
    and [r["issue"] for r in tickets.load("repo28s")] == [81],
    str(sorted(p.name for p in reg28s.iterdir()))
)

# --- Review r1 fixes -----------------------------------------------------------------------------

import logging as _logging  # noqa: E402


class _Capture(_logging.Handler):
    """Collects the records a logger emits."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list = []

    def emit(self, record: _logging.LogRecord) -> None:
        self.records.append(record)


# Test 29: a corrupt registry warns once per change to the file, not once per load()
tickets._WARNED.clear()
reg29 = tickets.registry_path("repo_warn29")
reg29.parent.mkdir(parents=True, exist_ok=True)
reg29.write_text("{bad json")
cap29 = _Capture()
tickets.log.addHandler(cap29)
try:
    tickets.load("repo_warn29")
    tickets.load("repo_warn29")
    once29 = len(cap29.records)
    st29 = reg29.stat()
    os.utime(reg29, ns=(st29.st_atime_ns, st29.st_mtime_ns + 2_000_000_000))
    tickets.load("repo_warn29")
    again29 = len(cap29.records)
finally:
    tickets.log.removeHandler(cap29)
h.test_result(
    "Test 29a: two loads of a corrupt registry log one warning; touching the file warns again",
    once29 == 1 and again29 == 2,
    f"once={once29}, after_touch={again29}"
)

# Test 29b: rows that are not dicts with an int issue make mutators raise RegistryCorrupt
for name29, body29 in (("repo_bad29a", "[1, null]"), ("repo_bad29b", "[{}]")):
    reg = tickets.registry_path(name29)
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(body29)
    try:
        tickets.set_state(name29, 1, "done")
        got29 = "no error"
    except tickets.RegistryCorrupt:
        got29 = "RegistryCorrupt"
    except Exception as exc:  # noqa: BLE001
        got29 = type(exc).__name__
    h.test_result(f"Test 29b: a mutator on registry {body29} raises RegistryCorrupt", got29 == "RegistryCorrupt",
                  got29)

# Test 29c: load() keeps only the valid rows
reg29c = tickets.registry_path("repo_bad29c")
reg29c.parent.mkdir(parents=True, exist_ok=True)
reg29c.write_text(json.dumps([1, {"issue": 7, "state": "queued"}, None, {}]))
h.test_result("Test 29c: load() returns only the rows that have an int issue",
              [r["issue"] for r in tickets.load("repo_bad29c")] == [7],
              str(tickets.load("repo_bad29c")))

# Test 29d: a row with an unknown source is never launched; a missing source is still Tower's
rows29d = [
    {"issue": 301, "state": "queued", "source": "flwo3", "priority": "normal", "requires": []},
    {"issue": 302, "state": "queued", "source": "Backfill", "priority": "normal", "requires": []},
    {"issue": 303, "state": "queued", "source": 3, "priority": "normal", "requires": []},
    {"issue": 304, "state": "queued", "priority": "normal", "requires": []},
]
launch29d = [r["issue"] for r in tickets.next_to_launch(rows29d, [], 5)["launch"]]
h.test_result("Test 29d: next_to_launch skips unknown sources and launches the row with no source",
              launch29d == [304], str(launch29d))
h.test_result("Test 29e: source_of is None for an unknown source and tower for a missing one",
              [tickets.source_of(r) for r in rows29d[:3]] == [None, None, None]
              and tickets.source_of(rows29d[3]) == "tower",
              str([tickets.source_of(r) for r in rows29d]))

# Test 29f: a mutator waits a bounded time for a lock held by a live process, then raises RegistryBusy
tickets.add("repo_busy29", 401, "T", now=t(1))
saved_secs29 = tickets.MUTATOR_LOCK_SECS
lock_fd29 = os.open(str(tickets._lock_path("repo_busy29")), os.O_RDWR | os.O_CREAT, 0o644)
fcntl.flock(lock_fd29, fcntl.LOCK_EX)
tickets.MUTATOR_LOCK_SECS = 0.2
try:
    busy29 = []
    for call29 in (lambda: tickets.set_priority("repo_busy29", 401, "high"),
                   lambda: tickets.set_state("repo_busy29", 401, "done")):
        try:
            call29()
            busy29.append("no error")
        except tickets.RegistryBusy:
            busy29.append("RegistryBusy")
finally:
    tickets.MUTATOR_LOCK_SECS = saved_secs29
    os.close(lock_fd29)
h.test_result("Test 29f: mutators raise RegistryBusy when the lock stays held past MUTATOR_LOCK_SECS",
              busy29 == ["RegistryBusy", "RegistryBusy"], str(busy29))

# Test 29g: priority_of skips malformed rows and returns only a known priority
reg29g = tickets.registry_path("repo_prio29")
reg29g.parent.mkdir(parents=True, exist_ok=True)
reg29g.write_text(json.dumps([7, {"state": "queued"}, {"issue": 502, "priority": "bogus"},
                              {"issue": 503, "priority": "high"}]))
h.test_result("Test 29g: priority_of gives 30 for a junk priority and skips malformed rows",
              tickets.priority_of("repo_prio29", 502) == 30
              and tickets.priority_of("repo_prio29", 503) == 65
              and tickets.priority_of("repo_prio29", 999) == 30,
              str([tickets.priority_of("repo_prio29", n) for n in (502, 503, 999)]))

# Test 29h: a live orchestrator backfills a flow dir that has no row, once every BACKFILL_EVERY_TICKS ticks
root29 = TMP / "root29"
root29.mkdir()
flow29 = FlowDir.create("repo_bf29", 601, "Flow", root29)
flow29.set_flow_state(FlowState(stage="implement", status="running"))
tickets.registry_path("repo_bf29").write_text("[]")  # the flow dir has no row now
saved_acq29 = tower_orch.Orchestrator.acquire
saved_rel29 = tower_orch.Orchestrator.release
tower_orch.Orchestrator.acquire = lambda self: None  # type: ignore[assignment]
tower_orch.Orchestrator.release = lambda self: None  # type: ignore[assignment]
try:
    orch29 = tower_orch.Orchestrator("repo_bf29", str(root29), TickGateway(), {})
    orch29.run_forever(poll_secs=0, max_ticks=tower_orch.BACKFILL_EVERY_TICKS - 1)
    row_before29 = ticket_at("repo_bf29", 601)
    orch29.run_forever(poll_secs=0, max_ticks=1)
    row_after29 = ticket_at("repo_bf29", 601)
finally:
    tower_orch.Orchestrator.acquire = saved_acq29  # type: ignore[assignment]
    tower_orch.Orchestrator.release = saved_rel29  # type: ignore[assignment]
h.test_result(
    "Test 29h: a flow dir with no row gets a backfill row at the BACKFILL_EVERY_TICKS-th tick",
    row_before29 is None and row_after29 is not None and row_after29["source"] == "backfill",
    f"before={row_before29}, after={row_after29}"
)

h.summarize_and_exit()
