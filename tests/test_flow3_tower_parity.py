#!/usr/bin/env python3
"""inbox.collect and Tower's reader.snapshot agree on one fixture, and collect's value is pinned exactly."""
import fcntl
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-parity-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from scripts.flow3 import inbox, put_away, questions, stop_actions, stop_copy  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.tower import needs, reader  # noqa: E402

REPO = "proj"
NOW = datetime(2026, 3, 10, 15, 0, 0, tzinfo=timezone.utc)
CREATED = "2026-03-01T00:00:00+00:00"


def ts(day, hour=0):
    return "2026-03-%02dT%02d:00:00+00:00" % (day, hour)


def ev(day, hour, kind, **fields):
    return dict({"ts": ts(day, hour), "kind": kind}, **fields)


def make_flow(repo, name, issue, stage, status, events, review_round=0, sendbacks=0, **extra):
    path = TMP / "home" / repo / name
    path.mkdir(parents=True)
    doc = {"version": 1, "repo": repo, "issue": issue, "title": "Ticket %d" % issue, "created": CREATED,
           "flow": {"stage": stage, "status": status, "review_round": review_round, "sendbacks": sendbacks,
                    "stop": None},
           "data": {}}
    doc.update(extra)
    (path / "state.json").write_text(json.dumps(doc))
    (path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return path


def card(cid, status):
    return {"id": cid, "status": status, "kind": "behaviour", "decision": "Decide %s?" % cid,
            "why": "It came up.", "recommended": "a", "reversible": True,
            "options": [{"id": "a", "label": "A", "consequence": "does a"},
                        {"id": "b", "label": "B", "consequence": "does b"}],
            "answer": {"text": "A"} if status == "answered" else None}


def write_batch(path, created, cards):
    batch = {"stage": "plan", "status": "open", "created": created, "cards": cards}
    (path / "questions.json").write_text(json.dumps(batch))
    return batch


# -- the fixture: one flow per state ----------------------------------------------------------

running = make_flow(REPO, "1-running", 1, "implement", "running", [
    ev(9, 1, "call", cost_usd=2.0),
    ev(10, 1, "call", cost_usd=0.123456),
    ev(10, 2, "call", cost_usd="not-a-number"),
    ev(10, 3, "budget_soft", soft_usd=5.0),
])
open_flow = make_flow(REPO, "2-open-batch", 2, "plan", "waiting_human", [
    ev(10, 4, "call", cost_usd=1.0),
    ev(10, 5, "park"),
], budget_soft_noted=True)
open_batch = write_batch(open_flow, ts(4), [card("q-open", "open"), card("q-done", "answered")])
make_flow(REPO, "3-no-batch", 3, "plan", "waiting_human", [
    ev(2, 0, "park"),
    ev(3, 0, "park"),
    ev(5, 0, "note"),
])
answered_flow = make_flow(REPO, "4-all-answered", 4, "plan", "waiting_human", [
    ev(6, 0, "park"),
    ev(10, 6, "call", cost_usd="bad"),
])
answered_batch = write_batch(answered_flow, ts(2), [card("q-a", "answered")])
make_flow(REPO, "5-merge-gate", 5, "merge", "merge_gate", [
    ev(4, 0, "merge_gate"),
    ev(7, 0, "note"),
], review_round=2, sendbacks=1)
stopped = make_flow(REPO, "6-stopped", 6, "implement", "stopped", [
    ev(5, 0, "stop"),
    ev(8, 0, "note"),
])
(stopped / "stop.json").write_text(json.dumps({
    "cls": "runner", "reason": "the call failed", "stage": "implement", "evidence": "exit 1", "tried": [],
    "resume_command": "python3 -m scripts.flow3 resume proj 6"}))
make_flow(REPO, "7-done", 7, "merge", "done", [])


def row(name, issue, stage, status, cost, elapsed, last, alive=False, over=False, soft=None, rr=0, sb=0):
    return {"unsigned": 0, "split_into": [], "name": name, "repo": REPO, "issue": issue, "title": "Ticket %d" % issue, "stage": stage,
            "status": status, "review_round": rr, "sendbacks": sb, "cost_usd": cost, "elapsed_secs": elapsed,
            "created": CREATED, "last_activity": last, "alive": alive, "over_soft_budget": over,
            "soft_usd": soft, "held_by": []}


def item(name, issue, stage, since, **extra):
    out = {"flow": name, "repo": REPO, "issue": issue, "title": "Ticket %d" % issue, "stage": stage,
           "since": since}
    out.update(extra)
    return out


def parts(age, kind=0):
    """The score parts (#1130) of a priority-30 item with no quick return and no broken merge."""
    return {"priority": 30, "age": age, "quick_return": 0, "kind": kind, "broken_merge": 0}


def scored(it, age, kind=0):
    """`it` with the score keys `inbox.collect` adds (#1130)."""
    return dict(it, score=sum(parts(age, kind).values()), score_parts=parts(age, kind))


def drops(name, status, open_questions=(), merged_hint=False):
    """The `put_away_info` of a flow with no pull request, steps or agents. Only the token is taken from the code."""
    return {"status": status, "questions": list(open_questions), "pr": None, "steps": [], "panel_waiting": False,
            "agents": [], "unknown": [], "merged_hint": merged_hint,
            "token": put_away.summary(FlowDir(TMP / "home" / REPO / name))["token"]}


def days(day, hour=0):
    return float((day - 1) * 86400 + hour * 3600)


EXPECTED_FLOWS = [
    row("1-running", 1, "implement", "running", 2.1235, days(10, 3), ts(10, 3), alive=True, over=True, soft=5.0),
    row("2-open-batch", 2, "plan", "waiting_human", 1.0, days(10, 5), ts(10, 5), over=True),
    row("3-no-batch", 3, "plan", "waiting_human", 0.0, days(5), ts(5)),
    row("4-all-answered", 4, "plan", "waiting_human", 0.0, days(10, 6), ts(10, 6)),
    row("5-merge-gate", 5, "merge", "merge_gate", 0.0, days(7), ts(7), rr=2, sb=1),
    row("6-stopped", 6, "implement", "stopped", 0.0, days(8), ts(8)),
    row("7-done", 7, "merge", "done", 0.0, 0.0, ""),
]
# NOW is 2026-03-10T15:00Z, so an item since day 2, 3, 4 or 5 has waited 8.625, 7.625, 6.625 or 5.625 days:
# age 5*(2^days-1) rounded half up is 1969, 982, 489 or 242. No human_answer events, so every last_answer is "".
EXPECTED_QUESTIONS = [
    scored(item("4-all-answered", 4, "plan", ts(2), cards=[], markdown=questions.render_md(answered_batch),
                note="every question is answered; the flow continues when the answer is sent",
                last_answer="", answered_at="", followups=[], waited_on_by=[],
                put_away_info=drops("4-all-answered", "waiting_human")), 1969),
    scored(item("3-no-batch", 3, "plan", ts(3), cards=[], markdown="",
                note="parked, but no open question batch is recorded", last_answer="", answered_at="",
                followups=[], waited_on_by=[], put_away_info=drops("3-no-batch", "waiting_human")), 982),
    scored(item("2-open-batch", 2, "plan", ts(4), cards=[card("q-open", "open")],
                markdown=questions.render_md(open_batch), note="", last_answer="", answered_at="",
                followups=[], waited_on_by=[],
                put_away_info=drops("2-open-batch", "waiting_human",
                                    [{"id": "q-open", "text": "Decide q-open?"}])), 489),
]
EXPECTED_GATES = [scored(item("5-merge-gate", 5, "merge", ts(4), see="python3 -m scripts.flow3 gate 5",
                              created=CREATED, head=None, steps=None, last_answer="",
                              followups=[], waited_on_by=[],
                              put_away_info=drops("5-merge-gate", "merge_gate", merged_hint=True)), 489, kind=10)]
EXPECTED_STOPS = [scored(item("6-stopped", 6, "implement", ts(5), cls="runner", reason="the call failed",
                              evidence="exit 1", resume_command="python3 -m scripts.flow3 resume proj 6",
                              stale=False, blocked=None, worktree=None, dirty=[], dirty_protected=[],
                              git_in_progress="", last_refusal=None, last_answer="",
                              # #1395 commit count, #1396 plain wording, #1398 recheck and flow folder, #1420 the
                              # stop's own card (None: this stop.json has none)
                              commits_since=None, copy=stop_copy.describe("runner", "the call failed"),
                              actions=stop_actions.actions_for("runner", "the call failed"), card=None, made_at="",
                              recheck=None, flow_dir=str(TMP / "home" / REPO / "6-stopped"),
                              steps=None, followups=[], waited_on_by=[],
                              put_away_info=drops("6-stopped", "stopped")), 242)]  # #1292 a stopped card carries its human steps (none here)

h = Harness("Flow v3 and Tower parity")

lock_fd = os.open(str(running / ".run.lock"), os.O_WRONLY | os.O_CREAT, 0o600)
fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
try:
    # snapshot first: collect's probe creates .run.lock files, which must not influence the reader
    snap = reader.snapshot(REPO)
    data = inbox.collect(REPO, now=NOW)
finally:
    os.close(lock_fd)

# -- T1: parity ---------------------------------------------------------------------------------

snap_rows = {r["name"]: r for r in snap["flows"]}
data_rows = {r["name"]: r for r in data["flows"]}
# Tower adds stop_cls to a stopped flow's row for the Board (#1241); everything else matches the inbox
stop_classes = {n: r.pop("stop_cls") for n, r in snap_rows.items() if "stop_cls" in r}
h.test_result("T1 Tower names the stopped flow's stop class", stop_classes == {"6-stopped": "runner"},
              repr(stop_classes))
# Tower also gives each row its human-steps counts (#1292); the inbox row does not carry them
STEP_KEYS = ("steps_total", "steps_done", "steps_open", "steps_only")
step_counts = {n: {k: r.pop(k) for k in STEP_KEYS} for n, r in snap_rows.items()}
h.test_result("T1 Tower counts the human steps on every flow row (none here)",
              set(step_counts) == set(snap_rows) and all(c == {"steps_total": 0, "steps_done": 0, "steps_open": 0,
                                                              "steps_only": False} for c in step_counts.values()),
              repr(step_counts))
h.test_result("T1 flows are equal by name", snap_rows == data_rows, "%r != %r" % (snap_rows, data_rows))
SCORE_KEYS = ("score", "score_parts")  # added by inbox.collect; Tower scores in needs.queue (#1130)
for key in ("questions", "merge_gates", "stops"):
    unscored = [{k: v for k, v in i.items() if k not in SCORE_KEYS} for i in data[key]]
    h.test_result("T1 %s are equal and non-empty" % key, bool(data[key]) and snap[key] == unscored,
                  "%r != %r" % (snap[key], unscored))
    h.test_result("T1 every inbox %s item has score and score_parts" % key,
                  all(set(SCORE_KEYS) <= set(i) for i in data[key]), repr(data[key]))
tower_scores = {e["issue"]: (e["score"], e["score_parts"])
                for e in needs.queue({REPO: snap}, {}, {}, NOW, top=0, with_entries=True)["entries"]}
inbox_scores = {i["issue"]: (i["score"], i["score_parts"])
                for key in ("questions", "merge_gates", "stops") for i in data[key]}
h.test_result("T1 Tower's needs.queue and the inbox give every item the same score and parts",
              bool(inbox_scores) and tower_scores == inbox_scores, "%r != %r" % (tower_scores, inbox_scores))
h.test_result("T1 the running flow is alive on both sides",
              snap_rows.get("1-running", {}).get("alive") is True
              and data_rows.get("1-running", {}).get("alive") is True)

# -- T2: collect golden ---------------------------------------------------------------------------


def same(label, got, want):
    h.test_result(label, got == want, "got %r, want %r" % (got, want))


same("T2 top-level keys", sorted(data),
     sorted(["generated", "repo", "flows", "questions", "merge_gates", "stops", "today",
             "main_red", "alerts", "hidden_repos", "human_steps"]))
same("T2 hidden_repos", data["hidden_repos"], [])
same("T2 generated", data["generated"], NOW.isoformat())
same("T2 repo", data["repo"], REPO)
same("T2 flow rows", data["flows"], EXPECTED_FLOWS)
same("T2 row key order", [list(r) for r in data["flows"]], [list(r) for r in EXPECTED_FLOWS])
same("T2 questions, sorted by score (here the same as oldest first)", data["questions"], EXPECTED_QUESTIONS)
same("T2 merge gates", data["merge_gates"], EXPECTED_GATES)
same("T2 stops", data["stops"], EXPECTED_STOPS)
same("T2 today", data["today"], {"date": "2026-03-10", "cost_usd": 1.1235, "flows": 2})

# with no park, merge_gate or stop event, since falls back to the row's last activity
OTHER = "fallback"
make_flow(OTHER, "1-parked", 1, "plan", "waiting_human", [ev(2, 0, "note")])
make_flow(OTHER, "2-gate", 2, "merge", "merge_gate", [ev(3, 0, "note")])
make_flow(OTHER, "3-stopped", 3, "implement", "stopped", [ev(4, 0, "note")])
fallback = inbox.collect(OTHER, now=NOW)
same("T2 since falls back to last activity",
     [[i["since"] for i in fallback[k]] for k in ("questions", "merge_gates", "stops")],
     [[ts(2)], [ts(3)], [ts(4)]])
same("T2 a stop with no stop.json has empty fields",
     [(s["cls"], s["reason"], s["evidence"], s["resume_command"]) for s in fallback["stops"]],
     [("", "", None, "")])

h.summarize_and_exit()
