#!/usr/bin/env python3
"""The check queue's short lane (#983): short checks wait in their own lane, with their own limit."""
import io
import json
import os
import subprocess
import sys
from contextlib import ExitStack, redirect_stderr
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="check-queue-lanes-test-")).resolve()
QUEUE = TMP / "queue"
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(QUEUE)
os.environ.pop("CLAUDE_CHECK_QUEUE_HELD", None)
# run_all pins CLAUDE_CHECK_MAX_CONCURRENT to 0 for the suite; this file sets or deletes it itself.
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT", None)
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT_SHORT", None)
# Keep the per-repo limit files out of the developer's real config home.
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")

from scripts.workflow import check_queue as cq  # noqa: E402

h = Harness("Check queue lanes")

repo = TMP / "repo"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
key = cq.queue_key(repo)
short_key = cq.lane_key(key, cq.LANE_SHORT)
# A lookup mapping for cq.slot, never the environment of a child process.
NO_HELD = {}  # keeps-home (an explicit empty environment: a slot that holds nothing of this repo yet)


def tickets(k):
    d = QUEUE / k
    return sorted(d.glob("*.json")) if d.is_dir() else []


def events(k):
    path = QUEUE / k / "events.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


def set_flow(text):
    path = repo / ".claude" / "flow.yaml"
    if text is None:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def waits():
    """The wait and max-wait events logged so far in both lanes of the repo."""
    return [e for k in (key, short_key) for e in events(k) if e.get("event") in ("wait", "max-wait")]


def try_slot(lane, limit=None, max_wait=0.6, env=None):
    """Take one slot and leave at once. Returns (waits logged meanwhile, held env, on_wait calls).

    "Did not wait" is checked without the clock: every pass of the wait loop that does not get a turn calls
    on_wait and logs a 'wait' event before it sleeps, and a timeout logs 'max-wait'. So no on_wait call and no
    new event means the slot was granted (or passed through) on the first pass, however slow the machine is.
    """
    calls = []
    before = len(waits())
    with cq.slot(repo, label="probe-%s" % lane, limit=limit, max_wait=max_wait, lane=lane,
                 env=NO_HELD if env is None else env, on_wait=lambda pos, lim: calls.append((pos, lim))) as held:
        return waits()[before:], dict(held), calls


# --- keys and lanes -----------------------------------------------------------------------------------------
h.test_result("lane_key: the main lane is the repo key itself", cq.lane_key(key, cq.LANE_MAIN) == key)
h.test_result("lane_key: the short lane has its own key", short_key == key + ".short" and short_key != key)
h.test_result("lane_of_key reads the lane back",
              cq.lane_of_key(key) == cq.LANE_MAIN and cq.lane_of_key(short_key) == cq.LANE_SHORT)
h.test_result("holds: a held short-lane key holds the repo",
              cq.holds(repo, {cq.HELD_ENV: short_key}) and cq.holds(repo, {cq.HELD_ENV: key})
              and not cq.holds(repo, {cq.HELD_ENV: "other.short"}))

# --- the short lane's limit -----------------------------------------------------------------------------------
lim = cq.resolve_lane_limit(repo, cq.LANE_SHORT)
h.test_result("short limit defaults to 2", (lim.value, lim.source) == (2, "default"), str(lim))
h.test_result("the main lane keeps its own limit (default 1)",
              cq.resolve_lane_limit(repo, cq.LANE_MAIN).value == 1 == cq.resolve_limit(repo).value)
os.environ["CLAUDE_CHECK_MAX_CONCURRENT_SHORT"] = "3"
lim = cq.resolve_lane_limit(repo, cq.LANE_SHORT)
h.test_result("CLAUDE_CHECK_MAX_CONCURRENT_SHORT sets the short limit", (lim.value, lim.source) == (3, "env"),
              str(lim))
h.test_result("the short env leaves the main limit alone", cq.resolve_limit(repo).value == 1)
os.environ["CLAUDE_CHECK_MAX_CONCURRENT_SHORT"] = "zero"
err = io.StringIO()
with redirect_stderr(err):
    lim = cq.resolve_lane_limit(repo, cq.LANE_SHORT)
h.test_result("a faulty short env warns and falls through to the default",
              (lim.value, lim.source) == (2, "default") and "CLAUDE_CHECK_MAX_CONCURRENT_SHORT" in err.getvalue(),
              err.getvalue())
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT_SHORT")
set_flow('provider: local\ncheck:\n  full: "true"\n  max_concurrent_short: 4\n')
lim = cq.resolve_lane_limit(repo, cq.LANE_SHORT)
h.test_result("flow.yaml check.max_concurrent_short sets the short limit", (lim.value, lim.source) == (4, "flow.yaml"),
              str(lim))
os.environ["CLAUDE_CHECK_MAX_CONCURRENT_SHORT"] = "1"
h.test_result("the short env beats flow.yaml", cq.resolve_lane_limit(repo, cq.LANE_SHORT).value == 1)
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT_SHORT")
set_flow(None)
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
h.test_result("a main limit of 0 leaves the short lane unqueued too",
              cq.resolve_lane_limit(repo, cq.LANE_SHORT).value == 0)
waited, held, calls = try_slot(cq.LANE_SHORT)
h.test_result("main limit 0: a short check runs unqueued, with no ticket and nothing held",
              held == {} and calls == [] and not tickets(short_key), str(held))
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT")

# --- behaviour: lanes do not wait on each other ----------------------------------------------------------------
with cq.slot(repo, label="suite run", lane=cq.LANE_MAIN, env=NO_HELD) as main_held:
    waited, held, calls = try_slot(cq.LANE_SHORT)
    h.test_result("a short check starts at once while the main lane is full",
                  calls == [] and waited == [] and held.get(cq.HELD_ENV) == short_key,
                  "%s %s %s" % (waited, held, calls))
    waited, held, calls = try_slot(cq.LANE_MAIN, max_wait=0.4)
    h.test_result("a second main-lane check waits behind the first (limit 1)", calls and calls[0][1] == 1,
                  str(calls))
    h.test_result("the main ticket and its events carry lane main",
                  [json.loads(p.read_text()).get("lane") for p in tickets(key)] == ["main"]
                  and all(e.get("lane") == "main" for e in events(key)), str(events(key)))

with ExitStack() as stack:
    for n in range(2):
        stack.enter_context(cq.slot(repo, label="short %d" % n, lane=cq.LANE_SHORT, env=NO_HELD))
    h.test_result("two short checks run together (limit 2)", len(tickets(short_key)) == 2)
    h.test_result("short tickets carry lane short",
                  [json.loads(p.read_text()).get("lane") for p in tickets(short_key)] == ["short", "short"])
    waited, held, calls = try_slot(cq.LANE_SHORT, max_wait=0.4)
    h.test_result("a third short check waits (short limit 2)", calls and calls[0] == (1, 2), str(calls))
    waited, held, calls = try_slot(cq.LANE_MAIN)
    h.test_result("a full short lane does not hold up the main lane", calls == [] and waited == [],
                  "%s %s" % (waited, calls))
h.test_result("short-lane events carry lane short", events(short_key)
              and all(e.get("lane") == "short" for e in events(short_key)), str(events(short_key)[:2]))

# --- nested slots across lanes never deadlock ---------------------------------------------------------------------
# A holds main and its child asks for short; B holds short and its child asks for main. Both lanes full:
# each child must run at once on its parent's turn.
with ExitStack() as stack:
    a = stack.enter_context(cq.slot(repo, label="A", lane=cq.LANE_MAIN, env=NO_HELD))
    b1 = stack.enter_context(cq.slot(repo, label="B1", lane=cq.LANE_SHORT, env=NO_HELD))
    stack.enter_context(cq.slot(repo, label="B2", lane=cq.LANE_SHORT, env=NO_HELD))
    waited, held, calls = try_slot(cq.LANE_SHORT, env=dict(a))
    h.test_result("nested: holding main, a short check passes through though the short lane is full",
                  calls == [] and waited == [] and held == dict(a), "%s %s %s" % (waited, held, calls))
    waited, held, calls = try_slot(cq.LANE_MAIN, env=dict(b1))
    h.test_result("nested: holding short, a main check passes through though the main lane is full",
                  calls == [] and waited == [] and held == dict(b1), "%s %s %s" % (waited, held, calls))
    h.test_result("nested slots add no tickets", len(tickets(key)) == 1 and len(tickets(short_key)) == 2)

    # --- status lists both lanes ---------------------------------------------------------------------------------
    st = cq.status(repo)
    h.test_result("status(repo) reports both lanes of the repo",
                  set(st) == {key, short_key} and len(st[key]["running"]) == 1
                  and len(st[short_key]["running"]) == 2, str({k: len(v["running"]) for k, v in st.items()}))
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "check-queue.py"), "status"], cwd=repo,
                         capture_output=True, text=True, env=os.environ.copy())
    h.test_result("check-queue.py status names each lane", "main lane" in out.stdout and "short lane" in out.stdout,
                  out.stdout + out.stderr)

# --- an unknown lane is the main lane ----------------------------------------------------------------------------
with cq.slot(repo, label="odd", lane="bogus", env=NO_HELD) as held:
    h.test_result("an unknown lane queues in the main lane", held.get(cq.HELD_ENV) == key and len(tickets(key)) == 1,
                  str(dict(held)))

h.summarize_and_exit()
