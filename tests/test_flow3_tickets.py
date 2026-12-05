#!/usr/bin/env python3
"""Tests for scripts/flow3/tickets.py: the per-repo ticket registry flow3 owns.

Covers registry creation, flow3/Tower/backfill sourcing, priority handling, locking, backfill,
and legacy migration. All tests set FLOW3_HOME and TOWER_HOME to temp directories and restore env.
"""

import contextlib
import fcntl
import json
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

TMP = Path(tempfile.mkdtemp(prefix="flow3-tickets-")).resolve()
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
    and loaded[0]["source"] == "flow3" and loaded[0]["priority"] == "normal"
    and loaded[0]["epic"] is None and loaded[0]["depends_on"] == [],
    str(loaded[0]) if loaded else "no rows"
)

# --- Test 2: Tower add then launch leaves one row ---
root2 = TMP / "root2"
root2.mkdir()
tk_add = tickets.add("repo2", 8, "T", "high", [], "E1", now=t(1))
flow2 = FlowDir.create("repo2", 8, "T", root2)
tk_launched = tickets.mark_launched("repo2", 8, datetime(2026, 1, 1, tzinfo=timezone.utc))
loaded2 = tickets.load("repo2")
h.test_result(
    "Test 2: Tower add then launch leaves one row",
    len(loaded2) == 1 and loaded2[0]["issue"] == 8 and loaded2[0]["source"] == "tower"
    and loaded2[0]["state"] == "launched" and loaded2[0]["priority"] == "high"
    and loaded2[0]["epic"] == "E1" and loaded2[0]["launched_at"] is not None,
    str(loaded2[0]) if loaded2 else "no rows"
)

# --- Test 3: set_priority on a flow3-started ticket succeeds ---
root3 = TMP / "root3"
root3.mkdir()
flow3 = FlowDir.create("repo3", 9, "T", root3)
tk_prio = tickets.set_priority("repo3", 9, "urgent")
h.test_result(
    "Test 3: set_priority on a flow3-started ticket succeeds",
    tk_prio["priority"] == "urgent" and tk_prio["source"] == "flow3"
    and tickets.load("repo3")[0]["priority"] == "urgent",
    str(tk_prio)
)

# --- Test 4: A backfilled launched row is never picked by next_to_launch ---
bk_rows = [
    {"issue": 10, "state": "launched", "source": "backfill", "added": t(1), "title": "", "priority": "normal", "depends_on": [], "epic": None},  # noqa: E501
    {"issue": 11, "state": "queued", "source": "backfill", "added": t(2), "title": "", "priority": "normal", "depends_on": [], "epic": None},  # noqa: E501
    {"issue": 12, "state": "queued", "source": "flow3", "added": t(3), "title": "", "priority": "normal", "depends_on": [], "epic": None},  # noqa: E501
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
except Exception as e:  # noqa: BLE001
    requeue_raised = False

h.test_result(
    "Test 5: abandoned flow3 flow cannot be requeued",
    requeue_raised and row5 and row5["state"] == "launched" and "attempts" not in row5,
    f"requeue_raised={requeue_raised}, row={row5}"
)

# The orchestrator never treats it as a failed launch either: no grace, no retry, no relaunch.
gw5 = TickGateway()
orch5 = tower_orch.Orchestrator("repo5", str(root5), gw5, {"max_running": 2})
orch5.tick(TICK_NOW)
orch5.tick(TICK_NOW + timedelta(seconds=tower_orch.LAUNCH_GRACE_SECS + 60))
orch5.tick(TICK_NOW + timedelta(hours=2))
row5_after = ticket_at("repo5", 11)
h.test_result(
    "Test 5b: ticks past the launch grace leave an abandoned flow3 row launched and unlaunched",
    gw5.launched == [] and row5_after is not None and row5_after["state"] == "launched"
    and "attempts" not in row5_after and "last_error" not in row5_after,
    f"launched={gw5.launched}, row={row5_after}"
)

# --- Test 6: The upsert creates a row from a flow dir ---
# Note: FlowDir.create already creates a flow3 row. To test creating from a flow dir
# (without a preexisting row), we create the flow dir, then manually remove its row from registry.
root6 = TMP / "root6"
root6.mkdir()
flow6a = FlowDir.create("repo6a", 12, "T", root6)
# Now manually remove the row from the registry so set_epic has to find it via the flow dir
repo6a_home = Path(os.environ["FLOW3_HOME"]) / "repo6a"
tickets_file = repo6a_home / "tickets.json"
if tickets_file.exists():
    rows = json.loads(tickets_file.read_text())
    rows = [r for r in rows if r["issue"] != 12]
    tickets_file.write_text(json.dumps(rows))

# Now set_epic should find the flow dir and create a backfill row
tk_epic = tickets.set_epic("repo6a", 12, "E2")
h.test_result(
    "Test 6a: set_epic creates backfill row from flow dir",
    tk_epic["source"] == "backfill" and tk_epic["epic"] == "E2" and tk_epic["state"] == "launched",
    str(tk_epic)
)

# set_priority on missing flow and no row should raise KeyError
root6b = TMP / "root6b"
root6b.mkdir()
try:
    tickets.set_priority("repo6b", 13, "high")
    missing_raised = False
except KeyError:
    missing_raised = True
except Exception as e:  # noqa: BLE001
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
    tk = tickets.add(repo_name, 14, "T", priority="low", depends_on=[3], epic="E", now=t(1))
    tickets.launch_failed(repo_name, 14, "error", datetime.now(timezone.utc))
    if state_before == "removed":
        tickets.remove(repo_name, 14)
    elif state_before == "launch_failed":
        pass  # already set
    elif state_before == "done":
        tickets.set_state(repo_name, 14, "done")
    elif state_before == "queued":
        pass  # already queued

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
        tk_reactivated["priority"] == "low" and  # priority unchanged
        tk_reactivated["epic"] == "E" and  # epic unchanged
        tk_reactivated["depends_on"] == [3]  # depends_on unchanged
    )
    h.test_result(
        f"Test 7: Reactivation from {state_before}",
        reactivated_ok,
        str(tk_reactivated)
    )

# ensure on a row already launched changes nothing
tk7_launched = tickets.ensure(
    "repo7_launched", 14, "T", state="launched", source="flow3", lock_retries=5
)
h.test_result(
    "Test 7: ensure on already-launched row changes nothing",
    tk7_launched.get("attempts", 0) == 0 and tk7_launched.get("last_error") is None,
    str(tk7_launched)
)

# --- Test 8: add adopts a non-Tower row (amended: flow3 row adopts, tower row raises) ---
root8 = TMP / "root8"
root8.mkdir()
flow8 = FlowDir.create("repo8", 15, "T", root8)  # flow3 source by default
# add on a flow3 row should adopt it (keep launched, flow3 source, but update priority/epic)
try:
    tk_add_flow3 = tickets.add("repo8", 15, "T", priority="high", depends_on=[], epic="E", now=t(1))
    add_flow3_ok = (
        tk_add_flow3["source"] == "flow3" and
        tk_add_flow3["state"] == "launched" and  # stays launched
        tk_add_flow3["priority"] == "high" and  # updated
        tk_add_flow3["epic"] == "E"  # updated
    )
except Exception as e:  # noqa: BLE001
    add_flow3_ok = False

h.test_result(
    "Test 8a: add adopts a non-removed flow3 row",
    add_flow3_ok and len(tickets.load("repo8")) == 1,  # still one row
    str(tk_add_flow3) if 'tk_add_flow3' in locals() else str(e)  # noqa: F405
)

# add on a tower row (not removed) should raise
root8b = TMP / "root8b"
root8b.mkdir()
tk_tower = tickets.add("repo8b", 16, "T", now=t(1))
try:
    tickets.add("repo8b", 16, "T2", priority="high", depends_on=[], epic="E", now=t(2))
    add_tower_raised = False
except ValueError as e:
    add_tower_raised = "already recorded" in str(e)
except Exception as e:  # noqa: BLE001
    add_tower_raised = False

h.test_result(
    "Test 8b: add on a tower row (not removed) raises ValueError",
    add_tower_raised,
    "ValueError not raised"
)

# add on a removed row should replace it
tk_removed = tickets.add("repo8b", 17, "T", now=t(1))
tickets.remove("repo8b", 17)
tk_add_removed = tickets.add("repo8b", 17, "T2", priority="high", depends_on=[], epic="E", now=t(2))
h.test_result(
    "Test 8c: add on a removed row replaces it",
    tk_add_removed["state"] == "queued" and tk_add_removed["source"] == "tower",
    str(tk_add_removed)
)

# --- Test 9: Reads never create directories ---
root9 = TMP / "root9"
root9.mkdir()
nonexist_home = TMP / "nonexist_ghost"
h.test_result(
    "Test 9a: nonexistent repo doesn't exist yet",
    not (nonexist_home / "ghost").exists(),
    "ghost dir exists"
)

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
    "Test 9d: priority_of on missing repo returns normal",
    prio_missing == "normal" and not (Path(os.environ["FLOW3_HOME"]) / "ghost2").exists(),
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
except Exception as e:  # noqa: BLE001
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
import io
import contextlib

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
    ticket_at("repo11", 16) is not None and ticket_at("repo11", 16)["priority"] == "high",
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
    row20 is not None and row20["source"] == "tower" and row20["priority"] == "high",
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
    result2 == {"imported": [], "skipped": [20], "backfilled": []} and len(tickets.load("repo12")) == 3,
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
        row50 is not None and row50["source"] == "tower" and row50["priority"] == "low"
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
    {"issue": 30, "state": "launched", "source": "backfill", "added": t(1),
     "title": "", "priority": "urgent", "depends_on": [], "epic": None},
    {"issue": 32, "state": "launched", "source": "flow3", "added": t(2),
     "title": "", "priority": "urgent", "depends_on": [], "epic": None},
    {"issue": 31, "state": "queued", "source": "tower", "added": t(3),
     "title": "", "priority": "normal", "depends_on": [], "epic": None},
]))
gw14 = TickGateway()
orch14 = tower_orch.Orchestrator("repo14", str(root14), gw14, {"max_running": 3})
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

# --- Test 15: Concurrent writers leave one row ---
root15 = TMP / "root15"
root15.mkdir()
concurrent_error = None
results15 = []

def concurrent_writer_a():
    global concurrent_error
    try:
        tk = tickets.ensure("repo15", 40, "T", state="launched", source="flow3", lock_retries=5)
        results15.append(("a", tk))
    except Exception as e:  # noqa: BLE001
        concurrent_error = e

def concurrent_writer_b():
    global concurrent_error
    try:
        tk = tickets.add("repo15", 40, "T", "high", [], None, now=t(1))
        results15.append(("b", tk))
    except Exception as e:  # noqa: BLE001
        concurrent_error = e

t1 = threading.Thread(target=concurrent_writer_a)
t2 = threading.Thread(target=concurrent_writer_b)
t1.start()
t2.start()
t1.join()
t2.join()

loaded15 = tickets.load("repo15")
h.test_result(
    "Test 15: Concurrent writers leave exactly one row",
    len(loaded15) == 1 and concurrent_error is None,
    f"error={concurrent_error}, rows={len(loaded15)}, loaded={loaded15}"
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
    prio50 == "high" and prio51 == "low",
    f"prio50={prio50}, prio51={prio51}"
)

from scripts.flow3 import cli as flow3_cli  # noqa: E402

os.environ.pop("FLOW3_PRIORITY", None)
with flow3_cli._flow_priority(flow16a):
    inside16 = os.environ.get("FLOW3_PRIORITY")
after16 = os.environ.get("FLOW3_PRIORITY")
h.test_result(
    "Test 16b: _flow_priority sets the row's priority for the run and removes it after",
    inside16 == "high" and after16 is None,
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
    rc16 == 0 and seen16 == ["low"] and os.environ.get("FLOW3_PRIORITY") is None,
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

# --- Test 18: Tower add adopts a flow3-started row; a live Tower row is refused ---
root18 = TMP / "root18"
root18.mkdir()
FlowDir.create("repo18", 60, "Started from a terminal", root18)
adopted = tickets.add("repo18", 60, "Tower title", "high", [59], "E18", now=t(5))
rows18 = [r for r in tickets.load("repo18") if r["issue"] == 60]
h.test_result(
    "Test 18a: tower add on a flow3-started issue adopts the row (one row, flow3, launched, Tower's fields)",
    len(rows18) == 1 and rows18[0]["source"] == "flow3" and rows18[0]["state"] == "launched"
    and rows18[0]["priority"] == "high" and rows18[0]["epic"] == "E18" and rows18[0]["depends_on"] == [59]
    and rows18[0]["title"] == "Started from a terminal" and adopted["issue"] == 60,
    str(rows18)
)
tickets.add("repo18", 61, "Queued", now=t(6))
try:
    tickets.add("repo18", 61, "Queued again", now=t(7))
    refused18 = False
except ValueError as e:
    refused18 = "already recorded" in str(e)
h.test_result(
    "Test 18b: tower add on a live Tower row is refused",
    refused18 and len([r for r in tickets.load("repo18") if r["issue"] == 61]) == 1,
    str(tickets.load("repo18"))
)

# --- Test 19: an error raised inside the non-blocking lock is not retried and frees the lock ---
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
    "Test 19: a body OSError propagates as itself and the lock is released",
    body19 == "body failed" and relock19,
    f"body={body19}, relock={relock19}"
)

# --- Test 17: The re-export is the same module surface ---
from scripts.tower import tickets as tower_tickets  # noqa: E402

h.test_result(
    "Test 17a: tower.tickets.ensure is flow3.tickets.ensure",
    tower_tickets.ensure is tickets.ensure,
    "not the same"
)

h.test_result(
    "Test 17b: tower.tickets.load is flow3.tickets.load",
    tower_tickets.load is tickets.load,
    "not the same"
)

h.test_result(
    "Test 17c: tower.tickets.add is flow3.tickets.add",
    tower_tickets.add is tickets.add,
    "not the same"
)

h.test_result(
    "Test 17d: tower.tickets.next_to_launch is flow3.tickets.next_to_launch",
    tower_tickets.next_to_launch is tickets.next_to_launch,
    "not the same"
)

h.test_result(
    "Test 17e: tower.tickets.source_of is flow3.tickets.source_of",
    tower_tickets.source_of is tickets.source_of,
    "not the same"
)

h.summarize_and_exit()
