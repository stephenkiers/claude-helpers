#!/usr/bin/env python3
"""The ticket directly ahead is the last element of `ahead`, and every wait surface names it.

Covers: the merge gate's stderr line and check-queue-wait event, the check queue's `wait` event, and
the legacy no-limit fallback, which status() and the waiter must size the same way.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="check-queue-nearest-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from _test_harness import Harness  # noqa: E402
from scripts.workflow import check_queue  # noqa: E402
from scripts.workflow import merge_queue  # noqa: E402

h = Harness("Check queue nearest ahead")

RUNNING = check_queue.Ahead("running-check", "/w/run")
WAITER = check_queue.Ahead("waiter-one", "/w/wait")

# nearest_ahead / behind_text: the last element is the ticket directly ahead.
h.test_result("nearest_ahead names the last element, the ticket directly ahead",
              check_queue.nearest_ahead([RUNNING, WAITER]) == WAITER)
h.test_result("nearest_ahead is None when nothing is ahead",
              check_queue.nearest_ahead([]) is None)
h.test_result("behind_text names the nearest ticket in the shared wording",
              check_queue.behind_text([RUNNING, WAITER]) == ", behind waiter-one in wait")
h.test_result("behind_text is empty when nothing is ahead", check_queue.behind_text([]) == "")

# The merge gate's stderr line and its check-queue-wait event name the waiter, not the running ticket.
events = []
real_slot = check_queue.slot
real_run_step = merge_queue.run_step
real_append = merge_queue.append_queue_log


@contextlib.contextmanager
def fake_slot(cwd, label="", limit=None, on_wait=None, max_wait=None, env=None, priority=0):
    on_wait(2, 1, [RUNNING, WAITER])
    yield check_queue.Held({})


check_queue.slot = fake_slot
merge_queue.run_step = lambda *a, **k: merge_queue.StepOutcome(success=True)
merge_queue.append_queue_log = events.append
stderr = io.StringIO()
try:
    with contextlib.redirect_stderr(stderr):
        merge_queue.run_gate_step("true", Path("/w/gate"), TMP / "gate.log")
finally:
    check_queue.slot = real_slot
    merge_queue.run_step = real_run_step
    merge_queue.append_queue_log = real_append

h.test_result("merge gate stderr line names the ticket directly ahead",
              stderr.getvalue().strip() ==
              "merge gate: waiting for a check-queue turn, position 2 (limit 1), behind waiter-one in wait",
              repr(stderr.getvalue()))
gate_events = [e for e in events if e.get("event") == "check-queue-wait"]
h.test_result("merge gate check-queue-wait event names the ticket directly ahead",
              len(gate_events) == 1 and gate_events[0].get("behind_label") == "waiter-one"
              and gate_events[0].get("behind_cwd") == "/w/wait",
              repr(gate_events))

# The check queue's `wait` event logs the same ticket as its printed line.
state_dir = TMP / "wait-state"
state_dir.mkdir(parents=True, exist_ok=True)
rows = [
    ("0000000001.json", {"label": "running-check", "cwd": "/w/run", "granted": 1.0, "priority": 0, "limit": 1}),
    ("0000000002.json", {"label": "waiter-one", "cwd": "/w/wait", "priority": 0, "limit": 1}),
    ("0000000003.json", {"label": "me", "cwd": "/w/me", "priority": 0, "limit": 1, "pid": os.getpid()}),
]
for i, (fname, body) in enumerate(rows):
    body = dict(body, enqueued=float(i + 1))
    (state_dir / fname).write_text(json.dumps(body))

captured = []
last = check_queue._report_wait(state_dir, "0000000003.json", 1,
                                lambda pos, lim, ahead: captured.append(list(ahead)), True, None)
h.test_result("on_wait receives both tickets ahead, running first then the waiter",
              captured == [[RUNNING, WAITER]], repr(captured))
wait_lines = [json.loads(line) for line in (state_dir / "events.jsonl").read_text().splitlines()]
wait_events = [e for e in wait_lines if e.get("event") == "wait"]
h.test_result("the wait event's ahead field names the ticket directly ahead",
              len(wait_events) == 1 and wait_events[0].get("ahead") == {"label": "waiter-one", "cwd": "/w/wait"},
              repr(wait_events))
h.test_result("_report_wait returns the key it reported", last == (2, (RUNNING, WAITER)), repr(last))

# Legacy no-limit tickets are sized by the repo's resolved limit (2) for status() and for the waiter.
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "2"
repo = TMP / "repo"
subprocess.run(["git", "init", "-q", str(repo)], check=True)
key = check_queue.queue_key(repo)
queue_dir = check_queue.queue_root() / key
queue_dir.mkdir(parents=True, exist_ok=True)
me = os.getpid()
started = check_queue._start_time(me)
legacy_rows = [
    ("0000000001.json", {"label": "legacy-a"}),
    ("0000000002.json", {"label": "legacy-b"}),
    ("0000000003.json", {"label": "waiter", "limit": 2, "priority": 0}),
]
for i, (fname, extra) in enumerate(legacy_rows):
    body = {"pid": me, "started": started, "cwd": str(repo), "enqueued": time.time() + i}
    body.update(extra)
    (queue_dir / fname).write_text(json.dumps(body))

entry = check_queue.status(repo).get(key, {})
status_running = [t.get("_file") for t in entry.get("running", [])]
status_waiting = [t.get("_file") for t in entry.get("waiting", [])]
tickets = check_queue._read_tickets(queue_dir)
waiter_ahead = [a.label for a in check_queue.tickets_ahead(tickets, "0000000003.json", 2)]
waiter_order = [str(t.get("_file")) for t in check_queue.grant_order(tickets, 2)]
h.test_result("status() counts both legacy no-limit tickets as running under the repo limit 2",
              status_running == ["0000000001.json", "0000000002.json"] and status_waiting == ["0000000003.json"],
              "running=%r waiting=%r" % (status_running, status_waiting))
h.test_result("the waiter counts the same legacy tickets as running, so it is not granted early",
              waiter_ahead == ["legacy-a", "legacy-b"] and waiter_order == ["0000000003.json"],
              "ahead=%r order=%r" % (waiter_ahead, waiter_order))

# The waiter's grant decision uses the same fallback as status(): _grant_self and next_to_grant size
# the legacy no-limit rows with the waiter's limit (2), so the waiter is not granted early.
h.test_result("next_to_grant with fallback 2 does not grant the waiter over the two legacy tickets",
              check_queue.next_to_grant(tickets, 2, fallback_limit=2) is None,
              repr(check_queue.next_to_grant(tickets, 2, fallback_limit=2)))
h.test_result("_grant_self with limit 2 returns 'wait' for the waiter behind the legacy tickets",
              check_queue._grant_self(queue_dir, "0000000003.json", 2, False) == "wait")
h.test_result("_grant_self did not write a grant for the waiter at limit 2",
              "granted" not in check_queue._read_tickets(queue_dir)[2])

# Contrast on a copy of the same state with the waiter's limit raised to 3: with fallback 3 and
# limit 3 both legacy tickets still run (2 < 3), so the waiter is granted. The limit-2 case above
# is not granted, so the limit argument is what decides.
contrast_dir = TMP / "legacy-contrast"
shutil.copytree(queue_dir, contrast_dir)
waiter_file = contrast_dir / "0000000003.json"
waiter_body = json.loads(waiter_file.read_text())
waiter_body["limit"] = 3
waiter_file.write_text(json.dumps(waiter_body))
h.test_result("next_to_grant with fallback 3 and limit 3 grants the waiter (contrast)",
              check_queue.next_to_grant(check_queue._read_tickets(contrast_dir), 3, fallback_limit=3)
              == "0000000003.json")
h.test_result("_grant_self with limit 3 grants the waiter (contrast, differs from limit 2)",
              check_queue._grant_self(contrast_dir, "0000000003.json", 3, False) == "granted")

# _report_wait with a two-argument (legacy) on_wait callback.
def make_wait_dir(name):
    d = TMP / name
    d.mkdir(parents=True, exist_ok=True)
    for fname, body in rows:
        (d / fname).write_text(json.dumps(dict(body, enqueued=float(int(fname[:10])))))
    return d


def wait_event_count(d):
    path = d / "events.jsonl"
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text().splitlines() if json.loads(line).get("event") == "wait")


def error_event_count(d):
    path = d / "events.jsonl"
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text().splitlines() if json.loads(line).get("event") == "on-wait-error")


# (a) two-argument callback: called with (position, limit), no Ahead list.
legacy_dir = make_wait_dir("wait-two-arg")
two_arg_calls = []
key_a = check_queue._report_wait(legacy_dir, "0000000003.json", 1,
                                 lambda pos, lim: two_arg_calls.append((pos, lim)), False, None)
h.test_result("two-argument on_wait is called with (position, limit)",
              two_arg_calls == [(2, 1)], repr(two_arg_calls))

# (b) passing the returned key back as last_key skips the callback and logs no new wait event.
key_b = check_queue._report_wait(legacy_dir, "0000000003.json", 1,
                                 lambda pos, lim: two_arg_calls.append((pos, lim)), False, key_a)
h.test_result("an unchanged key does not call on_wait again or log a new wait event",
              two_arg_calls == [(2, 1)] and wait_event_count(legacy_dir) == 1 and key_b == key_a,
              "calls=%r waits=%d" % (two_arg_calls, wait_event_count(legacy_dir)))

# (c) a raising callback: no exception escapes, the wait event is logged, and on-wait-error is logged.
raise_dir = make_wait_dir("wait-raise")


def raising_on_wait(pos, lim):
    raise RuntimeError("callback failed")


raised = None
try:
    check_queue._report_wait(raise_dir, "0000000003.json", 1, raising_on_wait, False, None)
except Exception as exc:  # pragma: no cover - this is the failure being tested for
    raised = exc
h.test_result("a raising on_wait callback does not escape _report_wait",
              raised is None, repr(raised))
h.test_result("a raising on_wait callback still logs the wait event and an on-wait-error event",
              wait_event_count(raise_dir) == 1 and error_event_count(raise_dir) == 1,
              "waits=%d errors=%d" % (wait_event_count(raise_dir), error_event_count(raise_dir)))

h.summarize_and_exit()
