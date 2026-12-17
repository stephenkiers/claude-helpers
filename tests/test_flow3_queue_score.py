#!/usr/bin/env python3
"""Queue scoring primitives (#1131): scripts/flow3/score.py (wait bonus, QueueScore, queue_total,
parse_queue_score, carried_parts) and scripts/flow3/queue_score.py (fresh_priority, inputs_for).

Written from the plan's Testing Strategy, tests 1-9.
"""
import _test_harness  # noqa: F401  (isolates direct runs)

import inspect
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-queue-score-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ.pop("FLOW3_PRIORITY", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import inbox, queue_score, score, tickets  # noqa: E402
from scripts.flow3.score import QueueScore, ScoreParts  # noqa: E402

h = Harness("flow3 queue score primitives")
ZERO = ScoreParts(0, 0, 0, 0, 0)


def iso(moment: datetime) -> str:
    return moment.isoformat()


def ev(kind: str, ts: str, **extra) -> dict:
    return dict(kind=kind, ts=ts, **extra)


def raised(fn) -> object:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        return exc


# --- 1. constants ---
h.test_result("1. QUEUE_WAIT_POINTS is 35 and QUEUE_WAIT_INTERVAL_SECS is 120.0",
              score.QUEUE_WAIT_POINTS == 35 and score.QUEUE_WAIT_INTERVAL_SECS == 120.0,
              f"{score.QUEUE_WAIT_POINTS}, {score.QUEUE_WAIT_INTERVAL_SECS!r}")

# --- 2. queue_wait_bonus ---
WAIT_TABLE = [(0, 0), (-5, 0), (1.7, 0), (1.72, 1), (5, 1), (60, 18), (120, 35), (240, 70), (330, 96),
              (342, 100), (786, 229), (787, 230), (2960, 863), (2965, 865), (3600, 1050)]
wrong = [(w, score.queue_wait_bonus(w), want) for w, want in WAIT_TABLE if score.queue_wait_bonus(w) != want]
h.test_result("2. queue_wait_bonus matches the table (linear, half up, no cap, negatives 0)", not wrong,
              f"(waited, got, want): {wrong}")
bad_inputs = [raised(lambda: score.queue_wait_bonus(float("nan"))), raised(lambda: score.queue_wait_bonus("x"))]
h.test_result("2. queue_wait_bonus gives 0 for nan and 'x' without raising", bad_inputs == [0, 0], str(bad_inputs))

# --- 3. queue_total ---
totals = (score.queue_total(None, 60), score.queue_total(None, 60, fallback_priority=10),
          score.queue_total(QueueScore("o/r", 5, 65, 0, 30, 0, 0), 10))
h.test_result("3. queue_total: no record 48, fallback 10 gives 28, record 65+30 at 10 s gives 98",
              totals == (48, 28, 98), str(totals))

# --- 4. parse_queue_score ---
GOOD = {"v": 1, "repo": "o/r", "issue": 5, "priority": 65, "age": 0, "quick_return": 30, "kind": 0,
        "broken_merge": 0}
parsed = score.parse_queue_score(dict(GOOD))
h.test_result("4. a v1 record parses and as_record() round-trips to the same dict",
              parsed is not None and parsed.as_record() == GOOD, str(parsed and parsed.as_record()))
missing = dict(GOOD)
del missing["kind"]
rejects = {
    "None": None, "[]": [], "v 2": dict(GOOD, v=2), "priority True": dict(GOOD, priority=True),
    "age -1": dict(GOOD, age=-1), "kind '10'": dict(GOOD, kind="10"), "missing kind": missing,
}
not_none = {name: raised(lambda v=v: score.parse_queue_score(v)) for name, v in rejects.items()}
not_none = {name: got for name, got in not_none.items() if got is not None}
h.test_result("4. parse_queue_score returns None (never raises) for malformed values", not not_none, str(not_none))
clamped = score.parse_queue_score(dict(GOOD, priority=150))
h.test_result("4. priority 150 parses as 100", clamped is not None and clamped.priority == 100, str(clamped))

# --- 5. carried_parts ---
DAY = "2026-03-02T"
QR_EVENTS = [ev("human_answer", DAY + "10:00:00+00:00"), ev("park", DAY + "10:00:30+00:00"),
             ev("human_answer", DAY + "11:00:30+00:00")]
QR_CREATED = DAY + "10:00:28+00:00"
qr = score.carried_parts(QR_EVENTS, QR_CREATED)
h.test_result("5. answer 10:00:00, batch created 10:00:28, final answer 11:00:30 carry quick_return 30 only",
              qr == ScoreParts(0, 0, 30, 0, 0), str(qr))
takes_now = "now" in inspect.signature(score.carried_parts).parameters
h.test_result("5. carried_parts takes no now: the result is the same at 11:00:31 or 3 days later",
              not takes_now and score.carried_parts(QR_EVENTS, QR_CREATED) == qr,
              f"params={list(inspect.signature(score.carried_parts).parameters)}")
no_batch = score.carried_parts(QR_EVENTS, None)
h.test_result("5. the same events with no batch time carry no quick_return (as inbox)",
              no_batch.quick_return == 0, str(no_batch))
gate = score.carried_parts([ev("merge_gate", DAY + "09:00:00+00:00"), ev("human_answer", DAY + "09:05:00+00:00")])
h.test_result("5. an answered merge gate carries kind 10", gate.kind == 10, str(gate))
broken = score.carried_parts([ev("stop", DAY + "09:00:00+00:00", stage="merge", cls="check"),
                              ev("human_answer", DAY + "09:10:00+00:00")])
h.test_result("5. an answered merge-stage check stop carries broken_merge 100", broken.broken_merge == 100, str(broken))
human_stop = score.carried_parts([ev("stop", DAY + "09:00:00+00:00", stage="merge", cls="human"),
                                  ev("human_answer", DAY + "09:10:00+00:00")])
h.test_result("5. an answered merge-stage human stop carries broken_merge 0",
              human_stop.broken_merge == 0, str(human_stop))
week_start = datetime(2026, 3, 2, 8, 0, 0, tzinfo=timezone.utc)
week = score.carried_parts([ev("park", iso(week_start)), ev("human_answer", iso(week_start + timedelta(days=7)))],
                           iso(week_start))
h.test_result("5. a question answered exactly 7 days after arrival carries age 635 and quick_return 0",
              week.age == 635 and week.quick_return == 0, str(week))

# --- 6. carried_parts equals score_item ---
C0 = datetime(2026, 3, 2, 12, 0, 0, tzinfo=timezone.utc)


def batch_events(partial: timedelta, final: timedelta, previous_answer: bool = False) -> list:
    rows = [ev("human_answer", iso(C0 - timedelta(seconds=30)))] if previous_answer else []
    return rows + [ev("park", iso(C0 + timedelta(seconds=2))), ev("human_answer", iso(C0 + partial)),
                   ev("human_answer", iso(C0 + final))]


def as_inbox(events: list, final: timedelta) -> ScoreParts:
    item = {"since": iso(C0), "last_answer": inbox.last_human_answer(events, iso(C0))}
    return score.score_item(item, "question", 0, now=C0 + final)


ev6 = batch_events(timedelta(minutes=10), timedelta(minutes=50))
got6, want6 = score.carried_parts(ev6, iso(C0)), as_inbox(ev6, timedelta(minutes=50))
h.test_result("6. a batch with a partial answer carries exactly what score_item gives the card",
              got6 == want6, f"carried={got6}, score_item={want6}")
ev6_long = batch_events(timedelta(days=1), timedelta(days=3))
got6_long = score.carried_parts(ev6_long, iso(C0))
h.test_result("6. the carried age runs from the batch's creation, not the partial answer (3 days: 35, not 15)",
              got6_long.age == 35 and got6_long == as_inbox(ev6_long, timedelta(days=3)), str(got6_long))
ev6_qr = batch_events(timedelta(minutes=10), timedelta(minutes=50), previous_answer=True)
got6_qr, want6_qr = score.carried_parts(ev6_qr, iso(C0)), as_inbox(ev6_qr, timedelta(minutes=50))
h.test_result("6. a batch created 30 s after the previous answer carries quick_return 30, equal to score_item",
              got6_qr == want6_qr and got6_qr.quick_return == 30, f"carried={got6_qr}, score_item={want6_qr}")

# --- 7. carried_parts returns zeros ---
zero_cases = {
    "no events": [],
    "no human_answer": [ev("park", DAY + "10:00:00+00:00"), ev("merge_gate", DAY + "10:05:00+00:00")],
    "newer arrival after the answer": [ev("park", DAY + "10:00:00+00:00"), ev("human_answer", DAY + "10:01:00+00:00"),
                                       ev("park", DAY + "10:30:00+00:00")],
    "unparseable ts only": [ev("park", "not a time"), ev("human_answer", ""), {"kind": "human_answer", "ts": 5}],
    "garbage rows": [None, 5, "x", [1, 2], {"kind": object()}, {"ts": DAY + "10:00:00+00:00"}],
}
nonzero = {name: raised(lambda rows=rows: score.carried_parts(rows, DAY + "10:00:00+00:00"))
           for name, rows in zero_cases.items()}
nonzero = {name: got for name, got in nonzero.items() if got != ZERO}
h.test_result("7. carried_parts is all zeros (never raising) for empty, unanswered, stale, unparseable and garbage events",
              not nonzero, str(nonzero))

# --- 8. fresh_priority ---
# Flow3 repo names are registry directory names; "o/r" is rejected by tickets.repo_dir, so a plain name is used.
REPO = "o.r"
tickets.add(REPO, 1, "base", priority=20)
tickets.add(REPO, 2, "dependant", priority=80, requires=[1])
h.test_result("8. #1 at 20, required by live #2 at 80, has fresh priority 80",
              queue_score.fresh_priority(REPO, 1) == 80, str(queue_score.fresh_priority(REPO, 1)))
os.environ["FLOW3_PRIORITY"] = "high"
h.test_result("8. no registry row with FLOW3_PRIORITY=high gives 65",
              queue_score.fresh_priority(REPO, 9) == 65, str(queue_score.fresh_priority(REPO, 9)))
os.environ.pop("FLOW3_PRIORITY")
h.test_result("8. no registry row and no FLOW3_PRIORITY gives 30",
              queue_score.fresh_priority(REPO, 9) == 30, str(queue_score.fresh_priority(REPO, 9)))


def broken_load(repo):
    raise OSError("registry exploded")


real_load = tickets.load
tickets.load = broken_load
try:
    os.environ["FLOW3_PRIORITY"] = "70"
    with_env = raised(lambda: queue_score.fresh_priority(REPO, 1))
    os.environ.pop("FLOW3_PRIORITY")
    without_env = raised(lambda: queue_score.fresh_priority(REPO, 1))
finally:
    tickets.load = real_load
h.test_result("8. a raising tickets.load falls back to FLOW3_PRIORITY (70), else 30",
              (with_env, without_env) == (70, 30), f"{with_env!r}, {without_env!r}")


# --- 9. inputs_for ---
class FakeFlow:
    def __init__(self, path: Path, events, repo=REPO, issue=1):
        self.path = path
        self._events = events
        self._doc = {"repo": repo, "issue": issue}

    def get(self, key, default=None):
        return self._doc.get(key, default)

    def events(self):
        if isinstance(self._events, Exception):
            raise self._events
        return list(self._events)


none_rec = queue_score.inputs_for(None)
h.test_result("9. inputs_for(None) has no repo or issue and every boost 0",
              none_rec.repo is None and none_rec.issue is None
              and (none_rec.age, none_rec.quick_return, none_rec.kind, none_rec.broken_merge) == (0, 0, 0, 0),
              str(none_rec))
torn_dir = TMP / "flow-torn"
torn_dir.mkdir()
(torn_dir / "questions.json").write_text(json.dumps({"created": QR_CREATED}))
torn = queue_score.inputs_for(FakeFlow(torn_dir, ValueError("torn events.jsonl")))
tail_dir = TMP / "flow-torn-tail"
tail_dir.mkdir()
(tail_dir / "questions.json").write_text(json.dumps({"created": QR_CREATED}))
h.test_result("9. events() raising ValueError gives every boost 0 and the fresh priority",
              torn == QueueScore(REPO, 1, 80, 0, 0, 0, 0), str(torn))
good_lines = "".join(json.dumps(row) + "\n" for row in QR_EVENTS)
(tail_dir / "events.jsonl").write_text(good_lines + '{"kind": "pa')
tail = queue_score.inputs_for(FakeFlow(tail_dir, ValueError("torn events.jsonl")))
(tail_dir / "events.jsonl").write_text('{"kind": "pa\n' + good_lines)
middle = queue_score.inputs_for(FakeFlow(tail_dir, ValueError("torn events.jsonl")))
bare_dir, batch_dir = TMP / "flow-bare", TMP / "flow-batch"
bare_dir.mkdir()
batch_dir.mkdir()
(batch_dir / "questions.json").write_text(json.dumps({"created": QR_CREATED}))
no_file = queue_score.inputs_for(FakeFlow(bare_dir, QR_EVENTS))
with_file = queue_score.inputs_for(FakeFlow(batch_dir, QR_EVENTS))
p = score.carried_parts(QR_EVENTS, None)
h.test_result("9. a torn last events line is skipped; a bad earlier line still gives zeros",
              tail == with_file and middle == QueueScore(REPO, 1, 80, 0, 0, 0, 0), f"tail={tail}, middle={middle}")
h.test_result("9. no questions.json gives the question_created=None result (with the file it differs: qr 30)",
              no_file == QueueScore(REPO, 1, 80, p.age, p.quick_return, p.kind, p.broken_merge)
              and with_file.quick_return == 30,
              f"no_file={no_file}, with_file={with_file}")

h.summarize_and_exit()
