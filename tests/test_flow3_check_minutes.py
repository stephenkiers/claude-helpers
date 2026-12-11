#!/usr/bin/env python3
"""Check minutes per flow3 ticket: the aggregation in scripts/flow3-check-minutes.py, and the queue wait checks.run reports."""
import importlib.util
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-minutes-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import checks  # noqa: E402
from scripts.workflow import check_queue  # noqa: E402

_spec = importlib.util.spec_from_file_location("flow3_check_minutes", ROOT / "scripts" / "flow3-check-minutes.py")
assert _spec is not None and _spec.loader is not None
minutes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(minutes)

h = Harness("Flow v3 check minutes")


def ev(repo, flow, mode, dur=None, wait=None, ts="2026-12-05T10:00:00Z", kind="check"):
    row = {"ts": ts, "kind": kind, "mode": mode, "ok": True, "repo": repo, "flow": flow}
    if dur is not None:
        row["duration_secs"] = dur
    if wait is not None:
        row["queue_wait_secs"] = wait
    return row


EVENTS = [
    # repo a: three flows ran fast; f1 twice. f3 only has an old event without timings.
    ev("a", "f1", "fast", 60.0, 30.0),
    ev("a", "f1", "fast", 60.0, 0.0),
    ev("a", "f2", "fast", 240.0, 120.0),
    ev("a", "f3", "fast"),
    ev("a", "f2", "full", 600.0, 0.0, ts="2026-11-20T10:00:00Z"),
    ev("a", "f1", "fast", 999.0, 999.0, kind="check-wait"),  # not a check event
    # repo b: one flow, only half-measured events
    ev("b", "g1", "fast", 120.0),
    ev("b", "g1", "full", 0.0, 0.0),
]

FAST_A = {"flows": 2, "unmeasured": 1, "check_minutes": {"median": 3.0, "total": 6.0},
          "queue_wait_minutes": {"median": 1.25, "total": 2.5}}
FULL_A = {"flows": 1, "unmeasured": 0, "check_minutes": {"median": 10.0, "total": 10.0},
          "queue_wait_minutes": {"median": 0.0, "total": 0.0}}
NONE_STATS = {"median": None, "total": None}
FAST_B = {"flows": 0, "unmeasured": 1, "check_minutes": NONE_STATS, "queue_wait_minutes": NONE_STATS}
FULL_B = {"flows": 1, "unmeasured": 0, "check_minutes": {"median": 0.0, "total": 0.0},
          "queue_wait_minutes": {"median": 0.0, "total": 0.0}}

CASES = [
    ("two repos, measured and unmeasured", EVENTS, {},
     {"repos": {"a": {"flows": 3, "modes": {"fast": FAST_A, "full": FULL_A}},
                "b": {"flows": 1, "modes": {"fast": FAST_B, "full": FULL_B}}}}),
    ("--repo keeps one repo", EVENTS, {"repo": "b"},
     {"repos": {"b": {"flows": 1, "modes": {"fast": FAST_B, "full": FULL_B}}}}),
    ("--since drops older events", EVENTS, {"repo": "a", "since": "2026-12-01"},
     {"repos": {"a": {"flows": 3, "modes": {"fast": FAST_A}}}}),
    ("--since after every event", EVENTS, {"since": "2027-01-01"}, {"repos": {}}),
    ("empty input", [], {}, {"repos": {}}),
    ("booleans are not timings", [ev("c", "x", "fast", True, False)], {},
     {"repos": {"c": {"flows": 1, "modes": {"fast": {"flows": 0, "unmeasured": 1, "check_minutes": NONE_STATS,
                                                      "queue_wait_minutes": NONE_STATS}}}}}),
]
for name, events, kwargs, want in CASES:
    got = minutes.aggregate(events, **kwargs)
    h.test_result("aggregate: %s" % name, got == want, "got %r" % (got,))

h.test_result("render: unmeasured modes show '-', never zero minutes",
              "median - total -" in minutes.render(minutes.aggregate([ev("c", "x", "fast")])))
h.test_result("render: no events", minutes.render({"repos": {}}) == "No check events found.\n")

# load_events reads <home>/<repo>/<flow>/events.jsonl and tags each row with its repo and flow
home = TMP / "loadhome"
(home / "r1" / "7-x").mkdir(parents=True)
(home / "r1" / "7-x" / "events.jsonl").write_text(
    '{"ts": "2026-12-05T00:00:00Z", "kind": "check", "mode": "fast", "duration_secs": 6.0, "queue_wait_secs": 0.0}\n'
    'not json\n')
(home / "r2" / "8-y").mkdir(parents=True)
(home / "r2" / "8-y" / "events.jsonl").write_text('{"kind": "start"}\n')
rows = minutes.load_events(home)
h.test_result("load_events: rows tagged with repo and flow, bad lines skipped",
              [(r["repo"], r["flow"], r["kind"]) for r in rows] == [("r1", "7-x", "check"), ("r2", "8-y", "start")],
              str(rows))
h.test_result("load_events: --repo filters by directory", [r["repo"] for r in minutes.load_events(home, "r2")] == ["r2"])
h.test_result("load_events: a missing home is empty", minutes.load_events(TMP / "nope") == [])

# The script runs end to end against FLOW3_HOME and prints JSON
proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "flow3-check-minutes.py"), "--json"],
                      env={**os.environ, "FLOW3_HOME": str(home)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                      universal_newlines=True)
h.test_result("script --json reads FLOW3_HOME", proc.returncode == 0 and '"r1"' in proc.stdout, proc.stdout + proc.stderr)
bad = subprocess.run([sys.executable, str(ROOT / "scripts" / "flow3-check-minutes.py"), "--since", "12/05"],
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
h.test_result("script: a bad --since is a usage error", bad.returncode == 2, bad.stderr)

# checks.run reports how long the slot made it wait, and 0.0 when it was not queued
work = TMP / "work"
work.mkdir()
subprocess.run(["git", "init", "-q", str(work)], check=True)


@contextmanager
def waiting_slot(cwd, label="", limit=None, on_wait=None, priority=check_queue.PRIORITY_NORMAL, **kwargs):
    time.sleep(0.5)
    yield {}


@contextmanager
def free_slot(cwd, label="", limit=None, on_wait=None, priority=check_queue.PRIORITY_NORMAL, **kwargs):
    yield {}


real_slot = check_queue.slot
try:
    check_queue.slot = waiting_slot
    waited = checks.run("true", work, "fast", 30, TMP / "logs" / "w.log")
    h.test_result("checks.run: a slot wait is reported as queue_wait_secs, not in duration_secs",
                  waited.queue_wait_secs >= 0.5 and waited.duration_secs < waited.queue_wait_secs,
                  "wait %s, duration %s" % (waited.queue_wait_secs, waited.duration_secs))
    check_queue.slot = free_slot
    free = checks.run("true", work, "fast", 30, TMP / "logs" / "f.log")
    h.test_result("checks.run: no wait in the slot rounds to 0.0",
                  checks.timing_fields(free)["queue_wait_secs"] == 0.0, str(free.queue_wait_secs))
finally:
    check_queue.slot = real_slot
unqueued = checks.run("true", work, "install", 30, TMP / "logs" / "i.log")
h.test_result("checks.run: an unqueued mode reports exactly 0.0", unqueued.queue_wait_secs == 0.0)
h.test_result("timing_fields: rounded to 0.1 s",
              checks.timing_fields(waited.__class__(**{**waited.__dict__, "duration_secs": 12.345,
                                                       "queue_wait_secs": 0.06})) ==
              {"duration_secs": 12.3, "queue_wait_secs": 0.1, "lane": waited.lane})
h.test_result("checks.run: `true` as the fast check runs in the short lane", waited.lane == "short", waited.lane)


# lane_breakdown (#983): run time and queue wait by mode and lane; reused results counted apart
def lev(repo, mode, dur, wait, lane=None, ts="2026-12-05T10:00:00Z", **extra):
    row = ev(repo, "f", mode, dur, wait, ts=ts)
    if lane is not None:
        row["lane"] = lane
    row.update(extra)
    return row


def secs(median, p90, total):
    return {"median": median, "p90": p90, "total": total}


TEN_FAST = [lev("a", "fast", float(n), 0.0, lane="short") for n in range(1, 11)]
LANE_CASES = [
    ("empty input", [], {}, {}),
    ("an event with no lane is main (an old event)", [lev("a", "full", 100.0, 20.0)], {},
     {"a": {"lanes": {"full": {"main": {"runs": 1, "run_secs": secs(100.0, 100.0, 100.0),
                                        "queue_wait_secs": secs(20.0, 20.0, 20.0)}}},
            "reused": {}, "wait_share": round(20.0 / 120.0, 3)}}),
    ("p90 is the nearest rank: the 9th of 10", TEN_FAST, {},
     {"a": {"lanes": {"fast": {"short": {"runs": 10, "run_secs": secs(5.5, 9.0, 55.0),
                                         "queue_wait_secs": secs(0.0, 0.0, 0.0)}}},
            "reused": {}, "wait_share": 0.0}}),
    ("one mode in both lanes, and reused results apart",
     [lev("a", "fast", 10.0, 0.0, lane="short"), lev("a", "fast", 30.0, 30.0, lane="main"),
      {"ts": "2026-12-05T10:00:00Z", "kind": "check_reused", "mode": "full", "ok": True, "repo": "a"},
      lev("a", "fast", 5.0, 5.0, lane="short", reused=True)], {},
     {"a": {"lanes": {"fast": {"main": {"runs": 1, "run_secs": secs(30.0, 30.0, 30.0),
                                        "queue_wait_secs": secs(30.0, 30.0, 30.0)},
                               "short": {"runs": 1, "run_secs": secs(10.0, 10.0, 10.0),
                                         "queue_wait_secs": secs(0.0, 0.0, 0.0)}}},
            "reused": {"fast": 1, "full": 1}, "wait_share": 0.429}}),
    ("only reused results: no runs, no share",
     [{"ts": "2026-12-05T10:00:00Z", "kind": "check_reused", "mode": "full", "ok": True, "repo": "b"}], {},
     {"b": {"lanes": {}, "reused": {"full": 1}, "wait_share": None}}),
    ("unmeasured events and other kinds are not runs",
     [ev("a", "f", "fast"), ev("a", "f", "fast", 9.0, 9.0, kind="check-wait")], {}, {}),
    ("--repo and --since filter like aggregate",
     [lev("a", "fast", 1.0, 0.0), lev("b", "fast", 2.0, 0.0), lev("b", "fast", 3.0, 0.0, ts="2026-11-01T00:00:00Z")],
     {"repo": "b", "since": "2026-12-01"},
     {"b": {"lanes": {"fast": {"main": {"runs": 1, "run_secs": secs(2.0, 2.0, 2.0),
                                        "queue_wait_secs": secs(0.0, 0.0, 0.0)}}},
            "reused": {}, "wait_share": 0.0}}),
]
for name, events, kwargs, want in LANE_CASES:
    got = minutes.lane_breakdown(events, **kwargs)
    h.test_result("lane_breakdown: %s" % name, got == want, "got %r" % (got,))

both = [lev("a", "fast", 10.0, 0.0, lane="short"), lev("a", "fast", 30.0, 30.0, lane="main"),
        {"ts": "2026-12-05T10:00:00Z", "kind": "check_reused", "mode": "full", "ok": True, "repo": "a"}]
text = minutes.render({"repos": minutes.aggregate(both)["repos"], "lanes": minutes.lane_breakdown(both)})
h.test_result("render: one line per mode and lane, the reused count and the waiting share",
              "fast         short    1 run(s)" in text and "fast         main     1 run(s)" in text
              and "full         reused 1 result(s)" in text and "waiting: 43% of all measured check time" in text,
              text)
h.test_result("render: a report without lanes keeps the per-ticket lines only",
              "by mode and lane" not in minutes.render(minutes.aggregate(both)))

h.summarize_and_exit()
