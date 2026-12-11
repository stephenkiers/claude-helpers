#!/usr/bin/env python3
"""Tower timeline (T03): record each change of (stage, status), time in state, stale.

Assumed interface (the implementation must conform; this file is the contract)
-----------------------------------------------------------------------------
Directory: ``$TOWER_HOME/<repo>/`` where ``repo`` is a plain repo name string such as "alpha".
``observe`` creates it if missing. Files: ``events.jsonl`` (one JSON object per line) and
``timeline-seen.json`` (last-seen state; its inner shape is private, tests only check it is not
needed to be read). ``events.jsonl`` may hold other kinds of rows; only rows with a "flow" key
are timeline rows, and these tests ignore any row without one.

``flows``: a list of flow dicts shaped like scripts.flow3.inbox.flow_row(), keys used:
    name (str, the flow id), issue (int), stage (str), status (str), last_activity (ISO-8601
    string, may be ""), alive (bool). "Waiting on the human" is status == "waiting_human".
    Other statuses used here: "running", "done".

``now``: a timezone-aware datetime (UTC). Row ``ts`` is ``now.isoformat()`` (any ISO-8601 string
that datetime.fromisoformat accepts after replacing a trailing "Z" with "+00:00" is fine).

Timeline row: {"ts": str, "flow": <flow name>, "issue": int, "from": str | None, "to": str}
where the state string is "<stage>/<status>" (for example "plan/running"). ``from`` is None on a
flow's first observation and otherwise the previous state string.

``observe(repo, flows, now) -> list[dict]``: returns the rows it appended (empty when nothing
changed). Writes nothing when no flow changed (events.jsonl is not even created).

``in_state_secs(repo, flow, now) -> float``: ``flow`` is the flow dict. Seconds from the ts of the
last timeline row for that flow to ``now``; if the flow has no row, seconds from its
``last_activity`` to ``now``; if neither exists, 0.0.

``is_stale(row, now, cfg) -> bool``: ``row`` is a flow dict that also carries ``in_state_secs``
(float). Stale when status == "waiting_human" and in_state_secs > stale.waiting_hours * 3600
(cfg is {"stale": {"waiting_hours": N}}; default 12 when cfg or the key is missing), or when
status == "running" and alive is false. ``now`` is accepted for interface symmetry.

``history(repo, flow) -> list[dict]``: ``flow`` is the flow name (str). That flow's timeline rows,
oldest first (append order), as written. Empty list for an unknown flow or repo.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-timeline-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import timeline  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
h = Harness("Tower timeline")


def flow(name, issue, stage, status, last_activity="", alive=True):
    return {"name": name, "issue": issue, "stage": stage, "status": status,
            "last_activity": last_activity, "alive": alive}


def events_path(repo):
    return TMP / "tower" / repo / "events.jsonl"


def rows(repo):
    p = events_path(repo)
    if not p.exists():
        return []
    out = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
    return [r for r in out if "flow" in r]


def parse(ts):
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))


# --- acceptance: first observation writes one row per flow with from null
a = flow("1-a", 1, "plan", "running")
b = flow("2-b", 2, "implement", "waiting_human")
ret = timeline.observe("alpha", [a, b], NOW)
got = rows("alpha")
h.test_result("first observation writes one row per flow", len(got) == 2
              and sorted(r["flow"] for r in got) == ["1-a", "2-b"], str(got))
h.test_result("first observation rows have from null", all(r["from"] is None for r in got), str(got))
h.test_result("first observation returns the appended rows", len(ret) == 2, str(ret))
h.test_result("first observation rows carry issue, to and ts",
              {r["flow"]: (r["issue"], r["to"]) for r in got}
              == {"1-a": (1, "plan/running"), "2-b": (2, "implement/waiting_human")}
              and all(parse(r["ts"]) == NOW for r in got), str(got))

# --- acceptance: no change writes nothing
before = events_path("alpha").read_bytes()
ret = timeline.observe("alpha", [a, b], NOW + timedelta(minutes=5))
h.test_result("no change writes nothing", events_path("alpha").read_bytes() == before and ret == [])
h.test_result("no change on a never-seen empty list creates no events file",
              timeline.observe("beta", [], NOW) == [] and not events_path("beta").exists())

# --- scope: a change writes {ts, flow, issue, from, to}
t1 = NOW + timedelta(hours=1)
a2 = flow("1-a", 1, "implement", "running")
ret = timeline.observe("alpha", [a2, b], t1)
got = rows("alpha")
h.test_result("a change appends exactly one row", len(got) == 3 and len(ret) == 1, str(got))
last = got[-1]
h.test_result("a change row has ts, flow, issue, from, to",
              set(["ts", "flow", "issue", "from", "to"]) <= set(last)
              and last["flow"] == "1-a" and last["issue"] == 1
              and last["from"] == "plan/running" and last["to"] == "implement/running"
              and parse(last["ts"]) == t1, str(last))
h.test_result("a status-only change is recorded",
              len(timeline.observe("alpha", [a2, flow("2-b", 2, "implement", "running")],
                                   t1 + timedelta(minutes=1))) == 1
              and rows("alpha")[-1]["from"] == "implement/waiting_human"
              and rows("alpha")[-1]["to"] == "implement/running")
h.test_result("the unchanged flow was not rewritten",
              [r["flow"] for r in rows("alpha")].count("1-a") == 2)

# state survives a fresh call (last-seen is persisted on disk, not in memory)
h.test_result("last-seen state is persisted in timeline-seen.json",
              (TMP / "tower" / "alpha" / "timeline-seen.json").exists())

# a new flow appearing later gets from null, others untouched
n = len(rows("alpha"))
c = flow("3-c", 3, "plan", "running")
timeline.observe("alpha", [a2, flow("2-b", 2, "implement", "running"), c], t1 + timedelta(minutes=2))
got = rows("alpha")
h.test_result("a flow first seen later gets from null",
              len(got) == n + 1 and got[-1]["flow"] == "3-c" and got[-1]["from"] is None, str(got[-1]))

# repos are separate
timeline.observe("beta", [flow("1-a", 1, "ship", "done")], NOW)
h.test_result("repos do not share timeline state",
              len(rows("beta")) == 1 and rows("beta")[0]["from"] is None
              and len([r for r in rows("alpha") if r["flow"] == "1-a"]) == 2)

# --- history order
hist = timeline.history("alpha", "1-a")
h.test_result("history returns only that flow, oldest first",
              [r["to"] for r in hist] == ["plan/running", "implement/running"]
              and all(r["flow"] == "1-a" for r in hist), str(hist))
h.test_result("history of an unknown flow or repo is empty",
              timeline.history("alpha", "nope") == [] and timeline.history("gamma", "1-a") == [])

# --- scope: in_state_secs from the last row, fallback to last_activity
secs = timeline.in_state_secs("alpha", a2, t1 + timedelta(hours=2))
h.test_result("in_state_secs counts from the last row", abs(secs - 7200.0) < 1.0, str(secs))
fresh = flow("9-z", 9, "plan", "waiting_human", last_activity=(NOW - timedelta(hours=5)).isoformat())
secs = timeline.in_state_secs("alpha", fresh, NOW)
h.test_result("in_state_secs falls back to last_activity when there is no row",
              abs(secs - 5 * 3600.0) < 1.0, str(secs))
secs = timeline.in_state_secs("alpha", flow("8-y", 8, "plan", "running"), NOW)
h.test_result("in_state_secs is 0 with no row and no last_activity", secs == 0.0, str(secs))

# --- acceptance: stale
def waiting(hours):
    r = flow("7-w", 7, "plan", "waiting_human")
    r["in_state_secs"] = hours * 3600.0
    return r


h.test_result("a flow waiting 13 hours is stale", timeline.is_stale(waiting(13), NOW, {}) is True)
h.test_result("a flow waiting 11 hours is not stale", timeline.is_stale(waiting(11), NOW, {}) is False)
h.test_result("waiting_hours from cfg overrides the default of 12",
              timeline.is_stale(waiting(3), NOW, {"stale": {"waiting_hours": 2}}) is True
              and timeline.is_stale(waiting(13), NOW, {"stale": {"waiting_hours": 24}}) is False)
h.test_result("a cfg with no stale key uses 12 hours",
              timeline.is_stale(waiting(13), NOW, {"other": 1}) is True
              and timeline.is_stale(waiting(11), NOW, {"stale": {}}) is False)
dead = flow("6-d", 6, "implement", "running", alive=False)
dead["in_state_secs"] = 0.0
h.test_result("a running flow with no live process is stale at once",
              timeline.is_stale(dead, NOW, {}) is True)
live = flow("5-l", 5, "implement", "running", alive=True)
live["in_state_secs"] = 100 * 3600.0
h.test_result("a running flow with a live process is not stale however long",
              timeline.is_stale(live, NOW, {}) is False)
done = flow("4-x", 4, "ship", "done", alive=False)
done["in_state_secs"] = 100 * 3600.0
h.test_result("a done flow is not stale", timeline.is_stale(done, NOW, {}) is False)

h.summarize_and_exit()
