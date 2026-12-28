#!/usr/bin/env python3
"""Behaviour tests for scripts/flow3/ticket_metrics.py: changed lines, times, spend and ticket rows."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-metrics-test-")
os.environ["FLOW3_HOME"] = _TMP

from _git_fixture import GitFixture  # noqa: E402
from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, state, ticket_metrics as tm  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import STOP_CLASSES, Event, FlowState, StageResult  # noqa: E402

h = Harness("flow3 ticket metrics")
T0 = datetime(2026, 1, 10, tzinfo=timezone.utc)
COUNTS = ("code_added", "code_removed", "test_added", "test_removed", "binary_files")


def check(name: str, got: Any, want: Any) -> None:
    h.test_result(name, got == want, "got %r, want %r" % (got, want))


def at(secs: float, day: int = 0) -> str:
    return (T0 + timedelta(days=day, seconds=secs)).isoformat()


def ev(secs: float, kind: str, day: int = 0, **fields: Any) -> Dict[str, Any]:
    return {"ts": at(secs, day), "kind": kind, **fields}


def tr(secs: float, status: str = "running", day: int = 0) -> Dict[str, Any]:
    return ev(secs, "transition", day, event="x", stage="", to_stage="implement", status=status)


def stop(secs: float, cls: str, day: int = 0) -> List[Dict[str, Any]]:
    return [tr(secs, "stopped", day), ev(secs, "stop", day, cls=cls, reason="r", stage="implement", evidence=None)]


def times(events: List[Dict[str, Any]]) -> Any:
    t = tm.flow_times(events)
    return tuple(None if v is None else round(v, 1) for v in (t.active_secs, t.person_wait_secs, t.idle_secs))


# T1
numstat = "3\t1\tT/a\n10\t2\tsrc/a\n4\t0\tT/b\n-\t-\timg.png\nnot a row\n\nx\ty\tsrc/bad\n"
check("T1 numstat split", tm.numstat_counts(numstat, lambda p: p.startswith("T/")),
      dict(zip(COUNTS, (10, 2, 7, 1, 1))))

# T2 + T3 share one git sandbox
git = GitFixture(Path(_TMP) / "git")
repo = git.repo_root


def commit(files: Dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(exist_ok=True)
        (repo / rel).write_text(text)
    git._run_git(["add", "-A"])
    git._run_git(["commit", "-m", "c"])


commit({"tests/test_a.py": "t1\nt2\nt3\n", "src/a.py": "c1\nc2\nc3\nc4\nc5\n"})
git._run_git(["checkout", "-b", "feature"])
commit({"tests/test_a.py": "t1\nt3\nn1\nn2\nn3\n", "src/a.py": "c1\nc3\nc5\nx1\nx2\nx3\nx4\n"})
git._run_git(["checkout", "main"])
commit({"tests/test_other.py": "o\n" * 20, "src/other.py": "o\n" * 30})
git._run_git(["checkout", "feature"])
git._run_git(["merge", "--no-edit", "main"])
OWN = dict(zip(COUNTS, (4, 2, 3, 1, 0)))
check("T2 only the branch's own lines", tm.changed_lines(repo, "main", "feature"), OWN)


class Recorder:
    def __init__(self) -> None:
        self.rows: List[Any] = []

    def event(self, kind: str, **fields: Any) -> None:
        self.rows.append((kind, fields))


class Broken:
    def event(self, kind: str, **fields: Any) -> None:
        raise OSError("disk full")


rec = Recorder()
tm.record_changed_lines(rec, repo, "main", "feature", "ship")
h.test_result("T3 writes one event with counts", len(rec.rows) == 1 and rec.rows[0][0] == "changed_lines"
              and rec.rows[0][1].get("at") == "ship" and {k: rec.rows[0][1].get(k) for k in COUNTS} == OWN
              and "error" not in rec.rows[0][1], str(rec.rows))
rec = Recorder()
tm.record_changed_lines(rec, repo, "main", "no-such-head", "merge")
h.test_result("T3 bad head writes an error event", len(rec.rows) == 1 and rec.rows[0][0] == "changed_lines"
              and bool(rec.rows[0][1].get("error")), str(rec.rows))
try:
    tm.record_changed_lines(Broken(), repo, "main", "feature", "ship")
    raised = ""
except Exception as exc:
    raised = repr(exc)
check("T3 a failing event() does not raise", raised, "")

# T4
events = [tr(0), tr(100, "waiting_human"), ev(100, "park", stage="plan"), ev(200, "park", stage="plan"), tr(300),
          tr(350, "merge_gate"), ev(350, "merge_gate", stage="merge_gate"), tr(750), tr(780, "done"),
          ev(780, "finish", stage="done")]
check("T4 active/person/idle", times(events), (180, 600, 0))

# T5: the waiting_human transitions mid-wait come from a refused or plain resume
events = [tr(0), *stop(10, "limit"), tr(40, "waiting_human"), tr(80), *stop(100, "merge-contended"), tr(145),
          *stop(200, "check"), tr(260, "waiting_human"), tr(400), ev(407, "finish", stage="done")]
check("T5 machine stops are idle, check stops are person", times(events), (92, 200, 115))

# T6
check("T6 STOP_BUCKET covers every stop class", set(tm.STOP_BUCKET), set(STOP_CLASSES))
check("T6 buckets are idle or person", set(tm.STOP_BUCKET.values()) - {"idle", "person"}, set())
check("T6 machine classes", sorted(tm.MACHINE_STOP_CLASSES), ["limit", "merge-contended", "split"])
check("T6 not_fit waits on a person", tm.STOP_BUCKET.get("not_fit"), "person")

# T7
for label, last_kind, last_secs in (("driver_start", "driver_start", 1100), ("stage_start", "stage_start", 100)):
    events = [tr(0), ev(100, "stage_start", stage="implement"), ev(1100, "driver_start", code_head="a" * 40),
              ev(1101, "driver_died", stage="implement", last_event=last_kind, last_ts=at(last_secs), log_tail=""),
              tr(1102), ev(1152, "finish", stage="done")]
    active, person, idle = times(events)
    h.test_result("T7 dead-driver gap is idle (last_ts at %s)" % label,
                  abs(active - 151) <= 1 and abs(idle - 1001) <= 1 and person == 0, str((active, person, idle)))

# T8
first = [tr(0), ev(20, "finish", stage="done")]
later = first + [tr(500), ev(900, "finish", stage="done")]
check("T8 nothing after the first finish", (times(later), tm.flow_times(later).finished_ts), ((20, 0, 0), at(20)))
events = [tr(0), tr(10, "merge_gate"), ev(10, "merge_gate", stage="merge_gate"),
          ev(510, "merged_elsewhere", pr=5, recorded_pr=5, previous_status="merge_gate",
             previous_stage="merge_gate"), tr(600), ev(700, "finish", stage="done")]
check("T8 merged_elsewhere closes the gate wait", (times(events), tm.flow_times(events).finished_ts),
      ((10, 500, 0), at(510)))


# T9
def chk(secs: float, kind: str = "check", **fields: Any) -> Dict[str, Any]:
    return ev(secs, kind, mode="full", ok=True, tree="t", **fields)


def checks_of(events: List[Dict[str, Any]]) -> Any:
    t = tm.flow_times(events)
    return (t.active_secs, t.check_secs, t.queue_wait_secs, t.check_unmeasured)


timed = chk(150, duration_secs=60.0, queue_wait_secs=40.0, lane="main")
skipped = [chk(160, "check_reused", duration_secs=7.0, queue_wait_secs=7.0),
           chk(170, reused=True, duration_secs=9.0, queue_wait_secs=9.0)]
line = {**ev(200, "merge_line_wait", got=True), "secs": 15.0}
end = ev(300, "finish", stage="done")
for name, rows, want in (
        ("queue wait leaves active alone", [tr(0), timed, end], (300, 60, 40, 0)),
        ("reused ignored, line wait added", [tr(0), timed, *skipped, chk(180), line, end], (300, 60, 55, 1)),
        ("no timed check is None, not 0", [tr(0), chk(150), end], (300, None, None, 1)),
        ("no transitions", [timed], (None, 60, 40, 0))):
    check("T9 " + name, checks_of(rows), want)
check("T9 no transitions: person and idle", times([timed])[1:], (None, None))
check("T9 check_timed", (tm.check_timed(timed), tm.check_timed(chk(1))), (True, False))

# T10: events written by the real engine under a controlled clock
clock = {"t": 0.0}
plan_runs = {"n": 0}


def stage_fn(name: str, secs: int) -> Any:
    def fn(_ctx: Any) -> StageResult:
        clock["t"] += secs
        if name == "plan":
            plan_runs["n"] += 1
            if plan_runs["n"] == 1:
                return StageResult("needs_human")
            clock["t"] += 10  # the second plan run is longer than the first
        return StageResult("done")
    return fn


stages = {n: stage_fn(n, s) for n, s in (("worktree", 10), ("plan", 20), ("spec_tests", 1), ("implement", 2),
                                          ("review", 3), ("fix", 0), ("ship", 4), ("merge", 50))}
flow = FlowDir.create("proj", 1, "Real run", Path(_TMP) / "proj")
real_now = state._now_iso
state._now_iso = lambda: at(clock["t"])
try:
    engine.run_flow(flow, Event("start"), stages, lambda f: f)
    clock["t"] += 500
    engine.run_flow(flow, Event("answered"), stages, lambda f: f)
    clock["t"] += 700
    engine.run_flow(flow, Event("merge_decision", decision="merge"), stages, lambda f: f)
finally:
    state._now_iso = real_now
check("T10 real engine events", times(flow.events()), (120, 1200, 0))


# T11
def call(cost: float, **fields: Any) -> Dict[str, Any]:
    return ev(1, "call", role="r", label="", model="m", cost_usd=cost, **fields)


spend = tm.flow_spend([call(1.0), ev(2, "stage_start", stage="plan"), call(2.0, parsed=True, timed_out=False),
                       call(0.0, parsed=False, timed_out=False), ev(3, "stage_end", stage="plan", outcome="done"),
                       ev(4, "stage_start", stage="implement"), call(4.0, parsed=True, timed_out=True)])
check("T11 spend", (spend.cost_usd, spend.plan_cost_usd, spend.unpriced_calls, spend.calls), (7.0, 2.0, 2, 4))

# T11b: review rounds after round 0 are priced apart (#1117); a fix stage between them is not counted.
spend = tm.flow_spend([ev(1, "stage_start", stage="review"), ev(1, "review_round", round=0), call(3.0),
                       ev(2, "stage_end", stage="review", outcome="done"), ev(2, "stage_start", stage="fix"), call(5.0),
                       ev(3, "stage_end", stage="fix", outcome="done"), ev(3, "stage_start", stage="review"),
                       ev(3, "review_round", round=1), call(0.5), call(0.25),
                       ev(4, "stage_end", stage="review", outcome="done"), ev(4, "stage_start", stage="ship"), call(1.0)])
check("T11b later review spend", (spend.cost_usd, spend.followup_review_cost_usd), (9.75, 0.75))

# T11c: what later review rounds found, and what of it reached the merge gate (#1117, owner's decision Q2).
doc = {"data": {"review": {"rounds": [
    {"round": 0, "findings": [{"id": "r0-1", "severity": "high", "bucket": "doing_it"}]},
    {"round": 1, "findings": [{"id": "r1-1", "severity": "high", "bucket": "doing_it"},
                              {"id": "r1-2", "severity": "low", "bucket": "doing_it"},
                              {"id": "r1-3", "severity": "critical", "status": "refuted"}]}]},
    "fix": {"rounds": [{"fixed": ["r0-1"]}, {"fixed": ["r1-1"], "regressions": [{"id": "x"}]}]}}}
check("T11c later findings", tm._followup_counts(doc), (2, 1, 2))
# F33: at gate uses the merge gate's own rules: a regression a later fix round fixed, a regression recorded twice,
# and a later finding carried into the next round as not landed are each counted once or not at all.
doc33 = {"data": {"review": {"rounds": [
    {"round": 0, "findings": []},
    {"round": 1, "findings": [{"id": "r1-1", "severity": "high", "bucket": "doing_it"}]},
    {"round": 2, "findings": [{"id": "r2-1", "severity": "high", "bucket": "doing_it", "source": "not_landed",
                               "repeat_of": "r1-1"}]}]},
    "fix": {"rounds": [{"fixed": [], "regressions": [{"id": "g0-1"}, {"id": "g0-2"}]},
                       {"fixed": ["g0-1"], "regressions": [{"id": "g0-2"}]}]}}}
check("F33 at gate counts what the gate lists open", tm._followup_counts(doc33), (2, 2, 2))
check("T11c no later round", tm._followup_counts({"data": {"review": {"rounds": [{"round": 0}]}}}), (None, None, None))

# T12
home = Path(temp_dir(prefix="flow3-metrics-home-"))
os.environ["FLOW3_HOME"] = str(home)


def make(issue: int, events: List[Dict[str, Any]], status: str = "done") -> FlowDir:
    f = FlowDir.create("proj", issue, "ticket %d" % issue, home / "root")
    f.set_flow_state(FlowState(stage="done" if status == "done" else "implement", status=status))
    (f.path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return f


def lines_ev(where: str, added: int) -> Dict[str, Any]:
    return ev(1, "changed_lines", at=where, base="b", head="h", code_added=added, code_removed=1,
              test_added=2, test_removed=0, binary_files=0)


def finish(day: int = 0) -> List[Dict[str, Any]]:
    return [tr(0, day=day), ev(10, "finish", day, stage="done")]


old = make(1, [tr(0), call(2.0), lines_ev("ship", 999), *stop(40, "check"), tr(70), *stop(70, "check")], "stopped")
abandoned = home / "_abandoned" / "proj"
abandoned.mkdir(parents=True)
old.path.rename(abandoned / (old.path.name + "-20260101-000000"))
make(1, [tr(0), call(1.0), lines_ev("ship", 50), tr(100, "merge_gate"), ev(100, "merge_gate", stage="merge_gate"),
         lines_ev("merge", 60), tr(160), ev(165, "finish", stage="done")])
make(2, [tr(0)], "stopped")
torn = make(3, [lines_ev("ship", 7), *finish(day=60)])
with (torn.path / "events.jsonl").open("a") as out:
    out.write('{"ts": "2026-')
make(4, finish()).set_data("review", {"rounds": [{"round": 0, "size": {"lines": 42, "light": True}}]})
make(5, [ev(0, "driver_start", code_head="abcdef0123456789", failed_imports=[]),
         ev(1, "driver_start", code_head="f" * 40, failed_imports=[]), tr(2),
         ev(9, "merged_elsewhere", pr=3, recorded_pr=3, previous_status="running", previous_stage="ship")])
(make(6, finish()).path / "state.json").write_text("{not json")

rows = tm.ticket_rows(home)
by = {r.issue: r for r in rows if not r.unreadable}
check("T12 one row per finished ticket", sorted(by), [1, 3, 4, 5])
if sorted(by) == [1, 3, 4, 5]:
    one = by[1]
    check("T12 both attempts summed", (one.attempts, one.cost_usd, one.active_secs, one.person_wait_secs),
          (2, 3.0, 145, 90))
    check("T12 lines from the done flow, merge wins", ((one.lines or {}).get("code_added"), one.lines_at),
          (60, "merge"))
    check("T12 ship only", ((by[3].lines or {}).get("code_added"), by[3].lines_at), (7, "ship"))
    check("T12 review0 fallback", (by[4].lines, by[4].lines_at, by[4].review_lines, by[4].light),
          (None, "review0", 42, True))
    check("T12 merged elsewhere and code head", (by[5].merged_elsewhere, by[5].code_head, one.merged_elsewhere),
          (True, "abcdef01", False))
h.test_result("T12 corrupt state gives an UNREADABLE row",
              len([r for r in rows if r.unreadable]) == 1 and "UNREADABLE" in tm.render(rows))
check("T12 since", [r.issue for r in tm.ticket_rows(home, since="2026-02-01") if not r.unreadable], [3])


# T13
def row(issue: int, title: str, **over: Any) -> Any:
    fields: Dict[str, Any] = dict(
        repo="proj", issue=issue, title=title, finished=None, attempts=1, lines=None, lines_at=None,
        review_lines=None, light=None, cost_usd=None, plan_cost_usd=None, unpriced_calls=0, active_secs=None,
        person_wait_secs=None, idle_secs=None, check_secs=None, queue_wait_secs=None, check_unmeasured=3,
        merged_elsewhere=False, code_head=None, unreadable=None)
    fields.update(over)
    return tm.TicketRow(**fields)


empty = tm.render([row(7, "blank")])
header = empty.splitlines()[0].lower()
h.test_result("T13 header has active, you, idle", all(w in header for w in ("active", "you", "idle")), header)
blank = next((ln for ln in empty.splitlines() if "blank" in ln), "")
h.test_result("T13 None prints '-', never 0", "-" in blank.split()
              and not re.search(r"(?<![\d.#-])0(\.0+)?(?![\d.])", blank), blank)
h.test_result("T13 '+' marks unpriced spend",
              bool(re.search(r"4\.25\s?\+", tm.render([row(7, "s", cost_usd=4.25, unpriced_calls=1)])))
              and not re.search(r"4\.25\s?\+", tm.render([row(7, "s", cost_usd=4.25)])))


def sized(n: int) -> Dict[str, int]:
    return dict(zip(COUNTS, (n, 0, 0, 0, 0)))


three = [row(11, "rowmid", lines=sized(50), finished=at(0, 1)),
         row(12, "rowbig", lines=sized(500), finished=at(0, 3)),
         row(13, "rowsmall", lines=sized(5), finished=at(0, 2))]


def order(text: str) -> List[str]:
    return re.findall(r"row(?:small|mid|big)", text)


by_lines = ["rowsmall", "rowmid", "rowbig"]
by_date = ["rowmid", "rowsmall", "rowbig"]
h.test_result("T13 default sort is by lines", order(tm.render(three)) in (by_lines, by_lines[::-1]),
              str(order(tm.render(three))))
h.test_result("T13 sort by date", order(tm.render(three, sort="date")) in (by_date, by_date[::-1]),
              str(order(tm.render(three, sort="date"))))
last = tm.render(three).rstrip().splitlines()[-1]
h.test_result("T13 ends with a count line", "3" in last and not order(last), last)
h.test_result("T13 no rows", "No finished flows found." in tm.render([]))

h.summarize_and_exit()
