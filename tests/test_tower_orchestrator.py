#!/usr/bin/env python3
"""
Tower T07: scripts/tower/orchestrator.py, the per-repo orchestrator loop (fake flow3 state, fake gateway).

No flow3 command is ever run: the gateway is a fake object that records calls (and, for reply, edits the
fake questions.json under a temporary FLOW3_HOME the way a real `flow3 reply` would).

Assumed interface (the scope leaves these open; the implementation must conform to this file):

  class Orchestrator(repo: str, repo_root: str | Path, gateway: Any, cfg: dict | None)
      Positional construction is guaranteed. The constructor does no I/O beyond validating the repo name;
      it never calls the gateway. `gateway` is any object with the methods of scripts.tower.flow3cli.Gateway:
          run_detached(repo_root, issue, title, priority, repo=None) -> dict
          resume(repo, issue, priority=None) -> dict
          reply(repo, issue, text, priority=None) -> dict
          answer_option(repo, issue, card, option, priority=None) -> dict
          merge(repo, issue, action, notes, priority=None) -> dict
      The driving calls get priority=<the ticket's priority> (tickets.priority_of).
      Each returns a dict with at least "exit" (int, or None in dry run), "stdout", "stderr".

  cfg shape (every key optional):
      {"max_running": int (default 2),       # running flows + launched-but-not-yet-seen tickets allowed
       "stale": {"waiting_hours": float}}    # passed through to timeline staleness; not used by tick here

  acquire() -> None
      Takes an exclusive, non-blocking flock on $TOWER_HOME/<repo>/orchestrator.lock and holds it until
      release() (or process exit). If another holder has it (another process, or another Orchestrator
      instance in this process, i.e. a second fd), raises store.LockBusy whose message is ONE line naming
      the repo (the CLI prints it and exits 1). On success, commands left in commands-running/ by a crash
      are finished as interrupted errors (never replayed) and <repo>/orchestrator.json says running.
  release() -> None
      Drops the orchestrator lock; afterwards another instance can acquire().

  tick(now: datetime) -> dict
      One pass. Does NOT itself take orchestrator.lock (acquire/run_forever do); it may take short-lived
      locks of its own. In order:
        1. read reader.snapshot(repo); timeline.observe(repo, snapshot["flows"], now)
        2. claim commands (commands.claim_one) in submit order; every claimed command is completed
           (commands.complete) with a result, success or failure; an exception in one command never stops
           the next and never escapes tick(). Expired and rejected commands are never run.
        3. mark a ticket done when the flow for its issue has status "done"
        4. unless paused: launch tickets.next_to_launch(...)["launch"] through
           gateway.run_detached(repo_root, issue, title, priority, repo=repo) (priority is the ticket's
           priority string), then tickets.mark_launched. A dry-run launch leaves the ticket queued; a
           failed one goes through tickets.launch_failed (backoff, then launch_failed).
           Counting against max_running: flows with status "running", plus tickets in state "launched"
           whose issue has no flow row yet. A flow waiting on the human holds no place.
      The orchestrator never calls gateway.merge on its own; only a "merge" command does.
      Returns a summary dict:
          {"consumed": [command ids, in the order consumed],
           "errors":   [ids of the consumed commands whose result has ok False],
           "launched": [issues launched this tick, in launch order],
           "done":     [issues whose ticket was marked done this tick]}
      Extra keys are allowed.

  Command handling (payloads as validated by scripts.tower.commands):
      add              -> tickets.add(repo, issue, title, priority (None when not given; 30 for a new row), requires, kind)
      set_priority     -> tickets.set_priority(repo, issue, priority)
      pause            -> control.json "paused" set to payload["paused"]
      retire_precedent -> precedents.set_retired(repo, decision_key, retired)
      resume           -> gateway.resume(repo, issue)
      reply            -> gateway.reply(repo, issue, text), plus a receipt (below)
      answer_option    -> gateway.answer_option(repo, issue, card, option)
      merge            -> gateway.merge(repo, issue, action, notes) (notes "" when absent), only while the
                          issue's flow is at its merge gate (and matches the payload's flow/head if given)
      requeue          -> tickets.requeue(repo, issue)

  Completed command result (the "result" key of commands-done/<ts>-<id>.json):
      {"ok": bool, "error": str | None, ...}
      ok True and error None on success. ok False and error a non-empty one-line string when the handler
      raised (it includes the exception message) or when a gateway call returned a non-zero, non-None
      "exit". Extra keys are allowed; a reply's result carries "receipt": <command id>.

  Receipt for a reply: $TOWER_HOME/<repo>/receipts/<command id>.json
      {"command": <command id>, "issue": int,
       "cards": [{"card": <card id>, "question": <card "decision" text, else "question", else "">,
                  "before": "open", "after": "answered" | "open", "answer": <str>}]}
      "cards" lists exactly the cards of that issue that were open before the gateway call, in their batch
      order. After the gateway returns, the orchestrator re-reads the flow's questions.json (read-only);
      "after" is "answered" when that card's status is now "answered", else "open". "answer" is always a
      string: the answer's text (else option id) when answered, "" when still open. "entries" (left out when
      empty) says how each card the reply touched was taken: {"question_id", "how", "text"}, from
      questions.reply_entries. Every gateway command
      (resume, reply, answer_option, merge) gets a receipt with at least command, kind, issue, status.

  control.json: $TOWER_HOME/<repo>/control.json, {"paused": bool, "repo_root": str}, written only by the
      orchestrator; present after the first tick with repo_root == str(repo_root) and paused False unless
      a pause command said otherwise. A new Orchestrator for the same repo honours the stored "paused".

  run_forever(poll_secs: float = 5, max_ticks: int | None = None) -> None
      acquire() (LockBusy if refused), then tick(datetime.now(timezone.utc)) repeatedly, sleeping
      poll_secs between ticks; returns after max_ticks ticks when given (None = forever), releasing the lock.
      A tick that raises is logged and recorded as last_error in orchestrator.json; the loop goes on.

  liveness(repo) -> {"alive", "last_tick", "last_error"}
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-orch-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import commands, store, tickets, timeline  # noqa: E402

FLOW3 = TMP / "flow3"
TOWER = TMP / "tower"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)

h = Harness("Tower orchestrator")

try:
    from scripts.tower import orchestrator  # noqa: E402
    from scripts.tower.orchestrator import Orchestrator  # noqa: E402
except Exception as exc:  # expected before the implementation exists
    h.test_result("scripts.tower.orchestrator imports", False, repr(exc))
    h.summarize_and_exit()


# ---- fixtures -----------------------------------------------------------------------------------
def make_flow(repo: str, issue: int, title: str, stage: str, status: str) -> FlowDir:
    flow = FlowDir.create(repo, issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    flow.event("start", note="fake")
    return flow


def set_status(flow: FlowDir, stage: str, status: str) -> None:
    flow.set_flow_state(FlowState(stage=stage, status=status))


def write_batch(flow: FlowDir, cards: List[Dict[str, Any]]) -> None:
    batch = {"stage": "plan", "created": "2026-12-01T00:00:00+00:00", "status": "open", "cards": cards}
    (flow.path / "questions.json").write_text(json.dumps(batch))


def card(cid: str, decision: str, status: str = "open", answer: Any = None) -> Dict[str, Any]:
    return {"id": cid, "decision": decision, "status": status, "answer": answer,
            "options": [{"id": "a", "label": "Option A"}, {"id": "b", "label": "Option B"}]}


ANSWER_Q1 = {"question_id": "q1", "option_id": "a", "text": "Option A", "source": "human",
             "principle_id": "", "reason": "the human said so", "verbatim_path": "", "settled_from": ""}


class FakeGateway:
    """Records every call. reply() answers card q1 of the replied issue and leaves the rest open."""

    def __init__(self) -> None:
        self.calls: List[tuple] = []
        self.raise_on: Dict[str, Exception] = {}
        self.exit_on: Dict[str, int] = {}
        self.dry_on: set = set()
        self.prios: List[tuple] = []

    def _ret(self, name: str) -> Dict[str, Any]:
        if name in self.raise_on:
            raise self.raise_on[name]
        code = self.exit_on.get(name, 0)
        if name in self.dry_on:
            return {"argv": ["python3", "-m", "scripts.flow3", name], "exit": None, "stdout": "",
                    "stderr": "", "dry_run": True}
        return {"argv": ["python3", "-m", "scripts.flow3", name], "exit": code, "stdout": "",
                "stderr": "boom from %s" % name if code else "", "dry_run": False}

    def run_detached(self, repo_root: Any, issue: int, title: str, priority: Any,
                     repo: Optional[str] = None) -> Dict[str, Any]:
        self.calls.append(("run_detached", str(repo_root), issue, title, priority, repo))
        return self._ret("run_detached")

    def resume(self, repo: str, issue: int, priority: Optional[str] = None, *, auto: bool = False) -> Dict[str, Any]:
        self.calls.append(("resume", repo, issue))
        self.prios.append(("resume", issue, priority))
        if issue == 99 and "resume99" in self.raise_on:
            raise self.raise_on["resume99"]
        return self._ret("resume")

    def reply(self, repo: str, issue: int, text: str, priority: Optional[str] = None) -> Dict[str, Any]:
        self.calls.append(("reply", repo, issue, text))
        self.prios.append(("reply", issue, priority))
        flow = FlowDir.find(repo, issue)
        assert flow is not None
        path = flow.path / "questions.json"
        batch = json.loads(path.read_text())
        for c in batch["cards"]:
            if c["id"] == "q1":
                c["status"] = "answered"
                c["answer"] = dict(ANSWER_Q1)
        path.write_text(json.dumps(batch))
        return self._ret("reply")

    def answer_option(self, repo: str, issue: int, card: str, option: str,
                      priority: Optional[str] = None) -> Dict[str, Any]:
        self.calls.append(("answer_option", repo, issue, card, option))
        self.prios.append(("answer_option", issue, priority))
        return self._ret("answer_option")

    def merge(self, repo: str, issue: int, action: str, notes: str,
              priority: Optional[str] = None) -> Dict[str, Any]:
        self.calls.append(("merge", repo, issue, action, notes))
        self.prios.append(("merge", issue, priority))
        return self._ret("merge")

    def named(self, name: str) -> List[tuple]:
        return [c for c in self.calls if c[0] == name]


def done_row(repo: str, cid: str) -> Optional[Dict[str, Any]]:
    d = TOWER / repo / "commands-done"
    for p in sorted(d.glob("*-%s.json" % cid)) if d.exists() else []:
        row = store.read_json(p)
        return row if isinstance(row, dict) else None
    return None


def result_of(repo: str, cid: str) -> Dict[str, Any]:
    row = done_row(repo, cid)
    res = row.get("result") if row else None
    return res if isinstance(res, dict) else {}


def ticket(repo: str, issue: int) -> Dict[str, Any]:
    return next((t for t in tickets.load(repo) if t["issue"] == issue), {})


def control(repo: str) -> Dict[str, Any]:
    data = store.read_json(TOWER / repo / "control.json", {})
    return data if isinstance(data, dict) else {}


def scenario(name: str, fn: Callable[[], None]) -> None:
    """Run one scenario; an unexpected exception is a failure, not a crash of the whole file."""
    try:
        fn()
    except Exception:
        h.test_result("%s ran without an unexpected exception" % name, False, traceback.format_exc())


# ---- scenario 1 (alpha): add, pause, launch up to max_running, priority, done, timeline, merge -----
def alpha() -> None:
    repo, root = "alpha", str(TMP / "repos" / "alpha")
    gw = FakeGateway()
    orch = Orchestrator(repo, root, gw, {"max_running": 2})
    gate = make_flow(repo, 50, "Alpha gate", "merge_gate", "merge_gate")  # not a ticket; never merged by itself

    # A paused repo consumes commands but launches nothing.
    c_pause = commands.submit(repo, "pause", {"paused": True})
    c_add10 = commands.submit(repo, "add", {"issue": 10, "title": "Ten"})
    c_add11 = commands.submit(repo, "add", {"issue": 11, "title": "Eleven", "priority": "high",
                                            "epic": "e1"})
    summary = orch.tick(NOW)
    h.test_result("paused: tick returns a summary dict", isinstance(summary, dict), repr(summary))
    h.test_result("paused: every command is consumed, in submit order",
                  summary.get("consumed") == [c_pause, c_add10, c_add11], repr(summary))
    h.test_result("paused: the command queue is empty afterwards", commands.pending(repo) == [])
    h.test_result("paused: a paused repo launches nothing",
                  summary.get("launched") == [] and gw.named("run_detached") == [], repr(gw.calls))
    h.test_result("paused: control.json records paused True and the repo root",
                  control(repo).get("paused") is True and control(repo).get("repo_root") == root,
                  repr(control(repo)))
    h.test_result("add command creates a queued ticket with its fields",
                  ticket(repo, 10).get("state") == "queued" and ticket(repo, 10).get("title") == "Ten" and
                  ticket(repo, 10).get("priority") == 30 and ticket(repo, 11).get("priority") == 65
                  and "epic" not in ticket(repo, 11), repr(tickets.load(repo)))
    h.test_result("completed commands carry ok True and error None",
                  all(result_of(repo, c).get("ok") is True and result_of(repo, c).get("error") is None
                      for c in (c_pause, c_add10, c_add11)),
                  repr([result_of(repo, c) for c in (c_pause, c_add10, c_add11)]))

    # Pause survives a new orchestrator instance for the same repo.
    orch2 = Orchestrator(repo, root, gw, {"max_running": 2})
    s2 = orch2.tick(NOW)
    h.test_result("paused: a new orchestrator honours the stored pause",
                  s2.get("launched") == [] and gw.named("run_detached") == [], repr(gw.calls))

    # set_priority updates the ticket.
    c_prio = commands.submit(repo, "set_priority", {"issue": 10, "priority": "urgent"})
    c_add12 = commands.submit(repo, "add", {"issue": 12, "title": "Twelve", "priority": "low"})
    s_prio = orch.tick(NOW)
    h.test_result("set_priority command updates the ticket", ticket(repo, 10).get("priority") == 100,
                  repr(ticket(repo, 10)))
    h.test_result("set_priority and add complete ok",
                  s_prio.get("consumed") == [c_prio, c_add12] and
                  result_of(repo, c_prio).get("ok") is True and result_of(repo, c_add12).get("ok") is True,
                  repr(s_prio))
    h.test_result("still paused: nothing launched", gw.named("run_detached") == [])

    # Unpause: launch the ready tickets up to max_running, by priority.
    c_unpause = commands.submit(repo, "pause", {"paused": False})
    s3 = orch.tick(NOW)
    h.test_result("unpaused: the unpause command is consumed", c_unpause in (s3.get("consumed") or []))
    h.test_result("control.json records paused False", control(repo).get("paused") is False, repr(control(repo)))
    h.test_result("unpaused: launches up to max_running in priority order",
                  s3.get("launched") == [10, 11], repr(s3))
    runs = gw.named("run_detached")
    h.test_result("launch goes through gateway.run_detached with repo root, issue, title and priority",
                  [(r[1], r[2], r[3], r[4]) for r in runs] ==
                  [(root, 10, "Ten", 100), (root, 11, "Eleven", 65)], repr(runs))
    h.test_result("launch passes repo=<repo> to run_detached", bool(runs) and all(r[5] == repo for r in runs),
                  repr(runs))
    h.test_result("launched tickets are marked launched",
                  ticket(repo, 10).get("state") == "launched" and ticket(repo, 11).get("state") == "launched"
                  and ticket(repo, 12).get("state") == "queued", repr(tickets.load(repo)))

    # Launched tickets with no flow yet still hold their places.
    s4 = orch.tick(NOW)
    h.test_result("launched tickets without a flow yet count against max_running",
                  s4.get("launched") == [] and len(gw.named("run_detached")) == 2, repr(gw.calls))

    # Flow 10 running, flow 11 waiting on the human: one place frees up.
    f10 = make_flow(repo, 10, "Ten", "implement", "running")
    f11 = make_flow(repo, 11, "Eleven", "plan", "waiting_human")
    s5 = orch.tick(NOW + timedelta(minutes=1))
    h.test_result("a flow waiting on the human holds no place, so the next ticket launches",
                  s5.get("launched") == [12] and ticket(repo, 12).get("state") == "launched", repr(s5))

    # Timeline row on state change.
    rows = timeline.history(repo, f10.name)
    h.test_result("a timeline row is written when a flow is first seen",
                  len(rows) == 1 and rows[0].get("to") == "implement/running", repr(rows))
    set_status(f10, "done", "done")
    s6 = orch.tick(NOW + timedelta(minutes=2))
    rows = timeline.history(repo, f10.name)
    h.test_result("a timeline row is written on a change of state",
                  len(rows) == 2 and rows[-1].get("from") == "implement/running" and
                  rows[-1].get("to") == "done/done", repr(rows))
    h.test_result("an unchanged flow gets no new timeline row", len(timeline.history(repo, f11.name)) == 1)
    h.test_result("a ticket is marked done when its flow is done",
                  ticket(repo, 10).get("state") == "done" and s6.get("done") == [10], repr(s6))
    s7 = orch.tick(NOW + timedelta(minutes=3))
    h.test_result("a done ticket is reported done only once", s7.get("done") == [], repr(s7))

    # The orchestrator never merges on its own; a merge command goes to the gateway.
    h.test_result("no merge is made without a merge command (a flow sits at its merge gate)",
                  gw.named("merge") == [], repr(gw.named("merge")))
    c_merge = commands.submit(repo, "merge", {"issue": 50, "action": "merge"})
    c_back = commands.submit(repo, "merge", {"issue": 50, "action": "send_back", "notes": "tighten tests"})
    orch.tick(NOW + timedelta(minutes=4))
    h.test_result("merge commands go to gateway.merge with action and notes",
                  gw.named("merge") == [("merge", repo, 50, "merge", ""),
                                        ("merge", repo, 50, "send_back", "tighten tests")],
                  repr(gw.named("merge")))
    h.test_result("merge commands complete ok", result_of(repo, c_merge).get("ok") is True and
                  result_of(repo, c_back).get("ok") is True)
    _ = gate

    # resume, answer_option and retire_precedent.
    c_res = commands.submit(repo, "resume", {"issue": 11})
    c_ans = commands.submit(repo, "answer_option", {"issue": 11, "card": "q1", "option": "b"})
    c_ret = commands.submit(repo, "retire_precedent", {"decision_key": "7:d1:2026-11-01", "retired": True})
    orch.tick(NOW + timedelta(minutes=5))
    h.test_result("resume command goes to gateway.resume", ("resume", repo, 11) in gw.calls, repr(gw.calls))
    h.test_result("answer_option command goes to gateway.answer_option",
                  ("answer_option", repo, 11, "q1", "b") in gw.calls, repr(gw.calls))
    retired = store.read_json(TOWER / repo / "precedents-retired.json", [])
    h.test_result("retire_precedent goes to precedents (the key is retired)",
                  isinstance(retired, list) and "7:d1:2026-11-01" in retired, repr(retired))
    h.test_result("resume, answer_option and retire_precedent complete ok",
                  all(result_of(repo, c).get("ok") is True for c in (c_res, c_ans, c_ret)),
                  repr([result_of(repo, c) for c in (c_res, c_ans, c_ret)]))
    h.test_result("alpha's orchestrator writes nothing in another repo's Tower directory",
                  not (TOWER / "beta").exists())


# ---- scenario 2 (beta): reply receipt ------------------------------------------------------------
def beta() -> None:
    repo, root = "beta", str(TMP / "repos" / "beta")
    gw = FakeGateway()
    orch = Orchestrator(repo, root, gw, {"max_running": 2})
    flow = make_flow(repo, 7, "Beta waiting", "plan", "waiting_human")
    write_batch(flow, [card("q0", "Already settled?", "answered", {"text": "yes"}),
                       card("q1", "Which store?"), card("q2", "Which cache?")])
    other = make_flow(repo, 8, "Beta other", "plan", "waiting_human")
    write_batch(other, [card("x1", "Other ticket's question?")])
    orch.tick(NOW)  # first sight

    cid = commands.submit(repo, "reply", {"issue": 7, "text": "Use the store; not sure about the cache."})
    summary = orch.tick(NOW + timedelta(minutes=1))
    h.test_result("reply: the command is consumed", summary.get("consumed") == [cid], repr(summary))
    h.test_result("reply goes to gateway.reply with the text verbatim",
                  gw.named("reply") == [("reply", repo, 7, "Use the store; not sure about the cache.")],
                  repr(gw.named("reply")))
    path = TOWER / repo / "receipts" / ("%s.json" % cid)
    rec = store.read_json(path, None)
    h.test_result("reply writes receipts/<command id>.json", isinstance(rec, dict), str(path))
    rec = rec if isinstance(rec, dict) else {}
    h.test_result("receipt names its command and issue", rec.get("command") == cid and rec.get("issue") == 7,
                  repr(rec))
    cards = rec.get("cards") or []
    h.test_result("receipt names each card that was open before, in batch order",
                  [c.get("card") for c in cards] == ["q1", "q2"], repr(cards))
    by = {c.get("card"): c for c in cards}
    h.test_result("receipt carries each card's question",
                  by.get("q1", {}).get("question") == "Which store?" and
                  by.get("q2", {}).get("question") == "Which cache?", repr(cards))
    h.test_result("receipt: every listed card was open before",
                  all(c.get("before") == "open" for c in cards), repr(cards))
    h.test_result("receipt: the answered card is answered, with what",
                  by.get("q1", {}).get("after") == "answered" and by.get("q1", {}).get("answer") == "Option A",
                  repr(by.get("q1")))
    h.test_result("receipt leaves an unanswered card as open with no answer",
                  by.get("q2", {}).get("after") == "open" and by.get("q2", {}).get("answer") == "",
                  repr(by.get("q2")))
    h.test_result("receipt says how the answered card was taken, in the person's words, and nothing for the open one",
                  rec.get("entries") == [{"question_id": "q1", "how": "read_as", "text": "the human said so"}],
                  repr(rec.get("entries")))
    h.test_result("receipt never mentions another ticket's card", "x1" not in json.dumps(rec))
    res = result_of(repo, cid)
    h.test_result("reply result is ok and points at its receipt",
                  res.get("ok") is True and res.get("receipt") == cid, repr(res))


# ---- scenario 3 (gamma): failing commands do not stop later ones ----------------------------------
def gamma() -> None:
    repo, root = "gamma", str(TMP / "repos" / "gamma")
    gw = FakeGateway()
    gw.raise_on["resume99"] = RuntimeError("flow3 exploded for 99")
    gw.exit_on["merge"] = 2
    orch = Orchestrator(repo, root, gw, {"max_running": 1})
    make_flow(repo, 21, "Gamma gate", "merge_gate", "merge_gate")
    c_bad = commands.submit(repo, "resume", {"issue": 99})
    c_unknown = commands.submit(repo, "set_priority", {"issue": 404, "priority": "high"})
    c_add = commands.submit(repo, "add", {"issue": 20, "title": "Twenty"})
    c_dup = commands.submit(repo, "add", {"issue": 20, "title": "Twenty again"})
    c_merge = commands.submit(repo, "merge", {"issue": 21, "action": "stop", "notes": "no"})
    c_nogate = commands.submit(repo, "merge", {"issue": 20, "action": "merge"})
    c_pause = commands.submit(repo, "pause", {"paused": True})
    try:
        summary = orch.tick(NOW)
        raised = ""
    except Exception as exc:
        summary, raised = {}, repr(exc)
    h.test_result("a failing command does not make tick raise", not raised, raised)
    h.test_result("a failing command does not stop later commands (all consumed in order)",
                  summary.get("consumed") == [c_bad, c_unknown, c_add, c_dup, c_merge, c_nogate, c_pause], repr(summary))
    h.test_result("later commands still take effect after a failure",
                  ticket(repo, 20).get("title") == "Twenty" and control(repo).get("paused") is True,
                  repr((tickets.load(repo), control(repo))))
    bad = result_of(repo, c_bad)
    h.test_result("a command whose gateway call raises is completed with an error",
                  done_row(repo, c_bad) is not None and bad.get("ok") is False and
                  isinstance(bad.get("error"), str) and "flow3 exploded for 99" in bad["error"] and
                  "\n" not in bad["error"], repr(bad))
    h.test_result("a command whose store call raises is completed with an error",
                  result_of(repo, c_unknown).get("ok") is False and result_of(repo, c_dup).get("ok") is False
                  and bool(result_of(repo, c_dup).get("error")), repr((result_of(repo, c_unknown),
                                                                      result_of(repo, c_dup))))
    h.test_result("a gateway call with a non-zero exit is completed with an error",
                  result_of(repo, c_merge).get("ok") is False and bool(result_of(repo, c_merge).get("error")),
                  repr(result_of(repo, c_merge)))
    h.test_result("a merge for an issue with no flow at its merge gate is refused without calling flow3",
                  result_of(repo, c_nogate).get("ok") is False and
                  "no flow" in str(result_of(repo, c_nogate).get("error")) and
                  [c for c in gw.named("merge") if c[2] == 20] == [], repr(result_of(repo, c_nogate)))
    h.test_result("the successful commands complete ok",
                  result_of(repo, c_add).get("ok") is True and result_of(repo, c_pause).get("ok") is True)
    h.test_result("summary lists the failed command ids",
                  summary.get("errors") == [c_bad, c_unknown, c_dup, c_merge, c_nogate], repr(summary))
    h.test_result("no command is left pending after the tick", commands.pending(repo) == [])


# ---- scenario 4 (delta): one orchestrator per repo -----------------------------------------------
def delta() -> None:
    repo, root = "delta", str(TMP / "repos" / "delta")
    first = Orchestrator(repo, root, FakeGateway(), {})
    first.acquire()
    h.test_result("acquire takes the flock on <repo>/orchestrator.lock",
                  (TOWER / repo / "orchestrator.lock").exists())

    second = Orchestrator(repo, root, FakeGateway(), {})
    try:
        second.acquire()
        code: Any = "no exception"
    except store.LockBusy as exc:
        code = str(exc)
    h.test_result("a second orchestrator in the same process is refused with LockBusy and a one-line message",
                  isinstance(code, str) and code.strip() != "" and "\n" not in code.strip() and repo in code,
                  repr(code))

    child = ("import sys; sys.path.insert(0, %r)\n"
             "from scripts.tower.orchestrator import Orchestrator\n"
             "from scripts.tower.store import LockBusy\n"
             "try:\n"
             "    Orchestrator(%r, %r, None, {}).acquire()\n"
             "except LockBusy as exc:\n"
             "    sys.exit(str(exc))\n"
             "print('acquired')\n") % (str(ROOT), repo, root)
    proc = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True, timeout=30,
                          env=dict(os.environ))
    err = proc.stderr.strip()
    h.test_result("a second orchestrator process exits 1", proc.returncode == 1,
                  "exit %s, stderr %r" % (proc.returncode, proc.stderr))
    h.test_result("a second orchestrator process prints exactly one line on stderr",
                  err != "" and "\n" not in err and "Traceback" not in err, repr(proc.stderr))
    h.test_result("a second orchestrator process never proceeds", "acquired" not in proc.stdout)

    first.release()
    third = Orchestrator(repo, root, FakeGateway(), {})
    try:
        third.acquire()
        ok = True
    except store.LockBusy:
        ok = False
    h.test_result("after release another orchestrator can acquire", ok)
    try:
        first.run_forever(poll_secs=0, max_ticks=1)
        refused = False
    except store.LockBusy:
        refused = True
    h.test_result("run_forever refuses to start while another orchestrator holds the repo", refused)
    third.release()


# ---- scenario 5 (epsilon): run_forever with a tick limit, default max_running ---------------------
def epsilon() -> None:
    repo, root = "epsilon", str(TMP / "repos" / "epsilon")
    gw = FakeGateway()
    orch = Orchestrator(repo, root, gw, {})
    for n in (31, 32, 33):
        commands.submit(repo, "add", {"issue": n, "title": "T%d" % n})
    orch.run_forever(poll_secs=0, max_ticks=2)
    h.test_result("run_forever returns after max_ticks and consumes the queue", commands.pending(repo) == [])
    h.test_result("default max_running is 2", len(gw.named("run_detached")) == 2, repr(gw.calls))
    after = Orchestrator(repo, root, gw, {})
    try:
        after.acquire()
        released = True
        after.release()
    except store.LockBusy:
        released = False
    h.test_result("run_forever releases the orchestrator lock when it returns", released)


# ---- scenario 6 (zeta): command lifecycle, receipts, priority ------------------------------------
def zeta() -> None:
    repo, root = "zeta", str(TMP / "repos" / "zeta")
    gw = FakeGateway()
    orch = Orchestrator(repo, root, gw, {"max_running": 0})
    make_flow(repo, 60, "Zeta gate", "merge_gate", "merge_gate")
    tickets.add(repo, 60, "Zeta gate", "urgent", [])
    # A command left running by a crash is finished as interrupted on acquire, never replayed.
    c_stuck = commands.submit(repo, "resume", {"issue": 60})
    claimed = commands.claim_one(repo)
    h.test_result("claim_one marks a command running", bool(claimed) and claimed.get("status") == "running",
                  repr(claimed))
    h.test_result("a claimed command reads as running", (commands.status(repo, c_stuck) or {}).get("status")
                  == "running", repr(commands.status(repo, c_stuck)))
    orch.acquire()
    try:
        st = commands.status(repo, c_stuck) or {}
        h.test_result("acquire finishes a left-over running command as an interrupted error",
                      st.get("status") == "error" and "interrupted" in str(st.get("detail")), repr(st))
        h.test_result("the interrupted command is never replayed", gw.named("resume") == [], repr(gw.calls))
        # An expired command is never run; a malformed one is rejected.
        c_old = commands.submit(repo, "resume", {"issue": 60}, ttl_secs=1e-6)
        bad_dir = TOWER / repo / "commands"
        (bad_dir / "00000000000000000001-abcdef.json").write_text(json.dumps(
            {"id": "abcdef", "kind": "nonsense", "payload": {}, "ts": 1}))
        c_res = commands.submit(repo, "resume", {"issue": 60})
        summary = orch.tick(NOW)
        h.test_result("an expired command is reported expired and not run",
                      c_old in (summary.get("expired") or []) and
                      (commands.status(repo, c_old) or {}).get("status") == "expired", repr(summary))
        h.test_result("a malformed command is reported rejected and not run",
                      "abcdef" in (summary.get("rejected") or []) and
                      (commands.status(repo, "abcdef") or {}).get("status") == "rejected", repr(summary))
        h.test_result("only the valid command reached flow3", gw.named("resume") == [("resume", repo, 60)],
                      repr(gw.calls))
        st = commands.status(repo, c_res) or {}
        h.test_result("a finished gateway command is ok with a receipt id and a finish time",
                      st.get("status") == "ok" and st.get("receipt_id") == c_res and bool(st.get("finished_at")),
                      repr(st))
        rec = store.read_json(TOWER / repo / "receipts" / ("%s.json" % c_res), {})
        h.test_result("a resume gets a receipt with kind, issue and status",
                      rec.get("kind") == "resume" and rec.get("issue") == 60 and rec.get("status") == "ok",
                      repr(rec))
        h.test_result("driving calls carry the ticket's priority", ("resume", 60, 100) in gw.prios,
                      repr(gw.prios))
        # A dry-run gateway result finishes as dry_run.
        gw.dry_on.add("answer_option")
        c_dry = commands.submit(repo, "answer_option", {"issue": 60, "card": "q1", "option": "a"})
        orch.tick(NOW)
        h.test_result("a dry-run gateway call finishes as dry_run",
                      (commands.status(repo, c_dry) or {}).get("status") == "dry_run",
                      repr(commands.status(repo, c_dry)))
        # A timed-out gateway call says flow3 may still be working.
        orig = gw.resume

        def slow(repo_: str, issue: int, priority: Optional[str] = None) -> Dict[str, Any]:
            return {"argv": [], "exit": -9, "stdout": "", "stderr": "", "dry_run": False, "timed_out": True}
        gw.resume = slow  # type: ignore[method-assign]
        c_slow = commands.submit(repo, "resume", {"issue": 60})
        orch.tick(NOW)
        gw.resume = orig  # type: ignore[method-assign]
        st = commands.status(repo, c_slow) or {}
        h.test_result("a timed-out gateway call is an error saying flow3 may still be working",
                      st.get("status") == "error" and "timeout" in str(st.get("detail")) and
                      "still" in str(st.get("detail")), repr(st))
        live = orchestrator.liveness(repo)
        h.test_result("liveness: alive with a last tick while the orchestrator holds the repo",
                      live.get("alive") is True and bool(live.get("last_tick")), repr(live))
    finally:
        orch.release()
    h.test_result("liveness: not alive after release", orchestrator.liveness(repo).get("alive") is False,
                  repr(orchestrator.liveness(repo)))
    h.test_result("liveness: an unknown repo is not alive",
                  orchestrator.liveness("never-seen") == {"alive": False, "last_tick": None, "last_error": None})


# ---- scenario 7 (eta): launch failures, backoff, dry-run launches, requeue ------------------------
def eta() -> None:
    repo, root = "eta", str(TMP / "repos" / "eta")
    gw = FakeGateway()
    orch = Orchestrator(repo, root, gw, {"max_running": 2})
    commands.submit(repo, "add", {"issue": 70, "title": "Seventy"})
    gw.dry_on.add("run_detached")
    s1 = orch.tick(NOW)
    h.test_result("a dry-run launch leaves the ticket queued",
                  ticket(repo, 70).get("state") == "queued" and s1.get("dry_run_launches") == [70]
                  and s1.get("launched") == [], repr((s1, ticket(repo, 70))))
    gw.dry_on.discard("run_detached")
    gw.exit_on["run_detached"] = 3
    s2 = orch.tick(NOW)
    tk = ticket(repo, 70)
    h.test_result("a failed launch keeps the ticket queued with an attempt count and a backoff",
                  tk.get("state") == "queued" and tk.get("attempts") == 1 and bool(tk.get("next_attempt_at"))
                  and "boom" in str(tk.get("last_error")) and s2.get("launch_errors"), repr((s2, tk)))
    n = len(gw.named("run_detached"))
    orch.tick(NOW + timedelta(seconds=5))
    h.test_result("a ticket in backoff is not launched again yet", len(gw.named("run_detached")) == n)
    orch.tick(NOW + timedelta(seconds=31))
    orch.tick(NOW + timedelta(seconds=200))
    tk = ticket(repo, 70)
    h.test_result("after the last attempt the ticket is launch_failed",
                  tk.get("state") == "launch_failed" and tk.get("attempts") == tickets.MAX_LAUNCH_ATTEMPTS, repr(tk))
    n = len(gw.named("run_detached"))
    orch.tick(NOW + timedelta(hours=2))
    h.test_result("a launch_failed ticket is never launched again by itself", len(gw.named("run_detached")) == n)
    gw.exit_on.pop("run_detached")
    c_rq = commands.submit(repo, "requeue", {"issue": 70})
    s3 = orch.tick(NOW + timedelta(hours=3))
    h.test_result("requeue puts the ticket back and it launches",
                  result_of(repo, c_rq).get("ok") is True and s3.get("launched") == [70] and
                  ticket(repo, 70).get("state") == "launched" and ticket(repo, 70).get("attempts") == 0,
                  repr((s3, ticket(repo, 70))))
    # Launched but no flow ever appears: after the grace period it counts as a failed attempt.
    s4 = orch.tick(NOW + timedelta(hours=3, seconds=orchestrator.LAUNCH_GRACE_SECS + 1))
    tk = ticket(repo, 70)
    h.test_result("a launched ticket with no flow after the grace period counts as a failed launch",
                  tk.get("attempts") == 1 and "no flow appeared" in str(tk.get("last_error")) and
                  any(e.get("issue") == 70 for e in s4.get("launch_errors") or []), repr((s4, tk)))


# ---- scenario 8 (theta): the merge guard ---------------------------------------------------------
def theta() -> None:
    repo, root = "theta", str(TMP / "repos" / "theta")
    gw = FakeGateway()
    orch = Orchestrator(repo, root, gw, {"max_running": 0})
    gate = make_flow(repo, 80, "Theta gate", "merge_gate", "merge_gate")
    make_flow(repo, 81, "Theta running", "implement", "running")
    c_other = commands.submit(repo, "merge", {"issue": 80, "action": "merge", "flow": "not-this-flow"})
    c_running = commands.submit(repo, "merge", {"issue": 81, "action": "merge"})
    c_ok = commands.submit(repo, "merge", {"issue": 80, "action": "merge", "flow": gate.name})
    orch.tick(NOW)
    h.test_result("a merge for a different flow than the one decided on is refused",
                  result_of(repo, c_other).get("ok") is False and "decide again" in
                  str(result_of(repo, c_other).get("error")), repr(result_of(repo, c_other)))
    h.test_result("a merge for a flow that is not at its merge gate is refused",
                  result_of(repo, c_running).get("ok") is False and "merge gate" in
                  str(result_of(repo, c_running).get("error")), repr(result_of(repo, c_running)))
    h.test_result("a merge for the matching flow at its merge gate reaches flow3",
                  result_of(repo, c_ok).get("ok") is True and gw.named("merge") == [("merge", repo, 80, "merge", "")],
                  repr((result_of(repo, c_ok), gw.named("merge"))))
    rec = store.read_json(TOWER / repo / "receipts" / ("%s.json" % c_other), {})
    h.test_result("a refused merge still gets a receipt with status error",
                  rec.get("status") == "error" and rec.get("kind") == "merge", repr(rec))


# ---- scenario 9 (iota): run_forever survives a failing tick ---------------------------------------
def iota() -> None:
    repo, root = "iota", str(TMP / "repos" / "iota")
    orch = Orchestrator(repo, root, FakeGateway(), {})
    calls = {"n": 0}

    def bad_tick(now: datetime) -> Dict[str, Any]:
        calls["n"] += 1
        raise RuntimeError("tick blew up %d" % calls["n"])
    orch.tick = bad_tick  # type: ignore[method-assign]
    try:
        orch.run_forever(poll_secs=0, max_ticks=3)
        raised = ""
    except Exception as exc:
        raised = repr(exc)
    h.test_result("run_forever keeps going after a tick raises", not raised and calls["n"] == 3,
                  raised or repr(calls))
    live = orchestrator.liveness(repo)
    h.test_result("a failed tick is recorded as last_error", "tick blew up 3" in str(live.get("last_error")),
                  repr(live))


scenario("alpha", alpha)
scenario("beta", beta)
scenario("gamma", gamma)
scenario("delta", delta)
scenario("epsilon", epsilon)
scenario("zeta", zeta)
scenario("eta", eta)
scenario("theta", theta)
scenario("iota", iota)

# -- #716: release_resume through the orchestrator (spec-blind round 2) -----------------------------
class _Refuse716(FakeGateway):
    def release_resume(self, repo: str, issue: int, priority: Optional[str] = None) -> Dict[str, Any]:
        self.calls.append(("release_resume", repo, issue, priority))
        return {"argv": [], "exit": 1, "stdout": "",
                "stderr": "resume refused: nothing changed in the worktree since this stop (same HEAD and working tree).",
                "dry_run": False}


_refuse_gw716 = _Refuse716()
_orch716 = Orchestrator("beta716", str(TMP / "repos" / "beta716"), _refuse_gw716, {"max_running": 2})
_cid716 = commands.submit("beta716", "release_resume", {"issue": 7})
_orch716.tick(NOW)
_rpath716 = TOWER / "beta716" / "receipts" / (_cid716 + ".json")
_rec716 = json.loads(_rpath716.read_text()) if _rpath716.exists() else {}
_done716 = done_row("beta716", _cid716) or {}
_blob716 = json.dumps({"receipt": _rec716, "done": _done716}, default=str)
h.test_result("716-34 a refused release_resume ends in an error that carries the refusal",
              "resume refused" in _blob716 and ('"status": "error"' in _blob716 or _rec716.get("status") == "error"),
              _blob716[:400])

# 35. no tower source touches fix_progress or writes stop.json / state.json
_tower_dir716 = Path(__file__).resolve().parent.parent / "scripts" / "tower"
_bad716 = []
for _p716 in sorted(_tower_dir716.glob("*.py")):
    _lines716 = _p716.read_text().splitlines()
    if any("fix_progress" in line for line in _lines716):
        _bad716.append(_p716.name + ": fix_progress")
    for _line716 in _lines716:
        if ("stop.json" in _line716 or "state.json" in _line716) and any(
                w in _line716 for w in ("write_text", "write_bytes", "os.replace(", "os.rename(", "json.dump(")):
            _bad716.append(_p716.name + ": " + _line716.strip())
h.test_result("716-35 no scripts/tower source touches fix_progress or writes stop.json or state.json",
              not _bad716, repr(_bad716))


h.summarize_and_exit()
