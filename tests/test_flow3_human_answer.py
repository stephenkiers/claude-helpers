#!/usr/bin/env python3
"""The human_answer event (#1130): which human CLI commands write it, with which `via`, and that the dead-driver
record and the ticket time split skip it. Driven in-process with fake stages (no model calls)."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-human-answer-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
PLAN = TMP / "fake-plan.json"
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)

from scripts.flow3 import cli, engine, questions, repoconfig, ticket_metrics  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import HUMAN_ANSWER, Event, FlowState, StageResult  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

h = Harness("flow3 human_answer event")

TWO_CARD_ISSUE = 2


def _two_card_question(issue: int, suffix: str) -> Dict[str, Any]:
    return {"id": "q-%d-plan-%s" % (issue, suffix), "kind": "risk", "reversible": True, "themes": ["fake"],
            "question": "Fake question %s for #%d?" % (suffix, issue),
            "context": "The fake plan step wants a human to choose (%s)." % suffix,
            "risk": "none: this is a test",
            "options": [{"id": "go", "label": "Go ahead", "consequence": "The flow continues"},
                        {"id": "wait", "label": "Hold", "consequence": "The flow stays parked"}],
            "recommended": "go"}


_fake_plan = flow3_fake_stages.REGISTRY["plan"]


def _plan_stage(ctx: Any) -> StageResult:
    """The fake plan stage, except that one issue parks a batch of two cards."""
    issue = int(ctx.flow.get("issue"))
    if issue != TWO_CARD_ISSUE:
        return _fake_plan(ctx)
    batch = questions.open_batch(ctx.flow)
    if batch is not None and batch.get("stage") == "plan":
        questions.take_answers(ctx, "plan")
        return StageResult("done", {})
    _, cards = questions.resolve(ctx, "plan", [_two_card_question(issue, "a"), _two_card_question(issue, "b")])
    return StageResult("needs_human") if cards else StageResult("done", {})


STAGES = dict(flow3_fake_stages.REGISTRY)
STAGES["plan"] = _plan_stage


def make_repo(name: str) -> Path:
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    seeded_repo(TMP, origin, clone, {"README.md": "hi\n"}, set_head=True)
    cfg = clone / ".claude" / "flow.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('provider: "local"\ncheck:\n  full: "true"\n')
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    for n in range(1, 13):
        (issues / ("%d.md" % n)).write_text("# Ticket %d\n\nBody of %d.\n" % (n, n))
    return clone


def call(argv: List[str], stdin: str = "") -> Any:
    out, err = io.StringIO(), io.StringIO()
    old = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv, stages=STAGES)
    finally:
        sys.stdin = old
    return rc, out.getvalue(), err.getvalue()


def plan(doc: Dict[str, Any]) -> None:
    PLAN.write_text(json.dumps(doc))


def flow_of(issue: int) -> FlowDir:
    f = FlowDir.find(REPO, issue)
    assert f is not None, "no flow for issue %d" % issue
    return f


def answers(issue: int) -> List[Dict[str, Any]]:
    return [e for e in flow_of(issue).events() if e.get("kind") == HUMAN_ANSWER]


def vias(issue: int) -> List[str]:
    return [str(e.get("via")) for e in answers(issue)]


proj = make_repo("proj")
REPO = repoconfig.repo_name(proj)
rc, out, err = call(["doctor", "--repo-root", str(proj)])
h.test_result("setup: doctor passes", rc == 0, out + err)

# ---- 14. reply ----------------------------------------------------------------------------------
plan({"1": {"plan": {"mode": "needs_human"}}})
rc, out, err = call(["run", "1", "--repo-root", str(proj)])
h.test_result("setup: issue 1 parks on one card", rc == 0 and flow_of(1).flow_state().status == "waiting_human"
              and vias(1) == [], out + err)
rc, out, err = call(["answer", "1", "--repo", REPO, "--wait"], "q-1-plan: go\n")
h.test_result("14 a reply that answers every open card appends exactly one human_answer with via reply",
              rc == 0 and vias(1) == ["reply"], "rc=%s vias=%r %s" % (rc, vias(1), out + err))

plan({})
rc, out, err = call(["run", str(TWO_CARD_ISSUE), "--repo-root", str(proj)])
two = flow_of(TWO_CARD_ISSUE)
batch = questions.open_batch(two) or {}
open_ids = sorted(str(c.get("id")) for c in batch.get("cards") or [] if c.get("status") == "open")
h.test_result("setup: issue 2 parks on two open cards",
              two.flow_state().status == "waiting_human" and len(open_ids) == 2, "%r %s" % (open_ids, out + err))
created_before = batch.get("created")
rc, out, err = call(["answer", str(TWO_CARD_ISSUE), "--repo", REPO, "--wait"], "q-2-plan-a: go\n")
after = questions.open_batch(two) or {}
still_open = [c.get("id") for c in after.get("cards") or [] if c.get("status") == "open"]
h.test_result("14 a reply that leaves a card open appends no human_answer",
              rc == 0 and still_open == ["q-2-plan-b"] and vias(TWO_CARD_ISSUE) == [],
              "rc=%s open=%r vias=%r %s" % (rc, still_open, vias(TWO_CARD_ISSUE), out + err))
h.test_result("14 a reply that leaves a card open keeps the batch created time",
              bool(created_before) and after.get("created") == created_before,
              "%r -> %r" % (created_before, after.get("created")))

# ---- 15. resume -----------------------------------------------------------------------------------
# A plain resume of a real stop drives for real; the --release and --commit variants get a stubbed drive, so they
# need no worktree changes to release or commit. The stub records the event the command would have driven.
plan({"3": {"plan": {"mode": "stop"}}})
rc, out, err = call(["run", "3", "--repo-root", str(proj)])
h.test_result("setup: issue 3 stops", rc == 2 and flow_of(3).flow_state().status == "stopped", out + err)
plan({})
rc, out, err = call(["resume", REPO, "3"])
h.test_result("15 resume of a stopped flow appends one human_answer with via resume",
              rc == 0 and vias(3) == ["resume"], "rc=%s vias=%r %s" % (rc, vias(3), out + err))

driven: List[Event] = []
real_drive = cli._drive
real_refusal = engine.resume_refusal
real_precheck = cli._commit_precheck_locked


def fake_drive(flow: FlowDir, event: Event, detach: bool, stages: Any, build_ctx: Any) -> int:
    driven.append(event)
    return 0


def stopped_flow(issue: int) -> FlowDir:
    plan({str(issue): {"plan": {"mode": "stop"}}})
    call(["run", str(issue), "--repo-root", str(proj)])
    plan({})
    f = flow_of(issue)
    assert f.flow_state().status == "stopped", "setup: issue %d did not stop" % issue
    return f


for _issue in (4, 5, 6, 7):
    stopped_flow(_issue)
cli._drive = fake_drive  # type: ignore[assignment]
engine.resume_refusal = lambda flow, event, build_ctx: (None, None)  # type: ignore[assignment]
cli._commit_precheck_locked = lambda flow, event, build_ctx: (None, None)  # type: ignore[assignment]
try:
    rc, out, err = call(["resume", REPO, "4", "--release"])
    h.test_result("15 resume --release appends one human_answer with via release",
                  rc == 0 and vias(4) == ["release"] and len(driven) == 1 and driven[0].release,
                  "rc=%s vias=%r %s" % (rc, vias(4), out + err))

    del driven[:]
    rc, out, err = call(["resume", REPO, "5", "--commit"])
    h.test_result("15 resume --commit appends one human_answer with via commit_resume",
                  rc == 0 and vias(5) == ["commit_resume"] and len(driven) == 1 and driven[0].commit,
                  "rc=%s vias=%r %s" % (rc, vias(5), out + err))

    del driven[:]
    rc, out, err = call(["resume", REPO, "6", "--auto"])
    h.test_result("15 resume --auto appends no human_answer",
                  rc == 0 and vias(6) == [] and len(driven) == 1, "rc=%s vias=%r %s" % (rc, vias(6), out + err))

    # A refused plain resume: the refusal is returned by resume_refusal.
    del driven[:]
    engine.resume_refusal = lambda flow, event, build_ctx: ("resume refused: test refusal", None)  # type: ignore
    rc, out, err = call(["resume", REPO, "7"])
    h.test_result("15 a refused resume appends no human_answer",
                  rc == 1 and "test refusal" in err and vias(7) == [] and driven == [],
                  "rc=%s vias=%r %s" % (rc, vias(7), out + err))
finally:
    cli._drive = real_drive  # type: ignore[assignment]
    engine.resume_refusal = real_refusal  # type: ignore[assignment]
    cli._commit_precheck_locked = real_precheck  # type: ignore[assignment]

# A real refusal, no stubs: --commit on a parked flow is refused before any git read.
plan({"8": {"plan": {"mode": "needs_human"}}})
call(["run", "8", "--repo-root", str(proj)])
rc, out, err = call(["resume", REPO, "8", "--commit"])
h.test_result("15 a refused resume --commit (flow is waiting_human) appends no human_answer",
              rc == 1 and flow_of(8).flow_state().status == "waiting_human" and vias(8) == [],
              "rc=%s vias=%r %s" % (rc, vias(8), out + err))

# ---- 16. merge decisions ----------------------------------------------------------------------------
plan({})
for issue in (9, 10, 11):
    call(["run", str(issue), "--repo-root", str(proj)])
    assert flow_of(issue).flow_state().status == "merge_gate", "setup: issue %d is not at the gate" % issue

rc, out, err = call(["merge", "9", "--repo", REPO, "--merge", "--wait"])
h.test_result("16 merge --merge appends one human_answer with via merge",
              rc == 0 and vias(9) == ["merge"], "rc=%s vias=%r %s" % (rc, vias(9), out + err))
rc, out, err = call(["merge", "10", "--repo", REPO, "--send-back", "notes", "--wait"])
h.test_result("16 merge --send-back appends one human_answer with via send_back",
              rc == 0 and vias(10) == ["send_back"], "rc=%s vias=%r %s" % (rc, vias(10), out + err))
rc, out, err = call(["merge", "11", "--repo", REPO, "--stop", "not now", "--wait"])
h.test_result("16 merge --stop appends no human_answer",
              rc == 2 and flow_of(11).flow_state().status == "stopped" and vias(11) == [],
              "rc=%s vias=%r %s" % (rc, vias(11), out + err))

# ---- 18. dead driver and ticket metrics skip human_answer ---------------------------------------------
OLD_START = {"ts": "2020-01-01T00:00:00+00:00", "kind": "driver_start", "code_head": "a" * 40, "failed_imports": []}
OLD_STAGE = {"ts": "2020-01-01T00:05:00+00:00", "kind": "stage_start", "stage": "implement"}
OLD_ANSWER = {"ts": "2020-01-01T00:06:00+00:00", "kind": HUMAN_ANSWER, "via": "reply", "stage": "implement",
              "status": "running"}
DONE_STAGES: Dict[str, Any] = {name: (lambda c: StageResult("done")) for name in flow3_fake_stages.STAGE_NAMES}

dead = FlowDir.create("dead.proj", 1, "Dead driver", TMP / "dead-root")
dead.set_flow_state(FlowState(stage="implement", status="running"))
with (dead.path / "events.jsonl").open("a") as handle:
    handle.writelines(json.dumps(row) + "\n" for row in (OLD_START, OLD_STAGE, OLD_ANSWER))
engine.run_flow(dead, Event("resume"), DONE_STAGES, lambda f: f, pin=True)
died = [e for e in dead.events() if e.get("kind") == "driver_died"]
h.test_result("18 driver_died after a trailing human_answer names stage_start, not human_answer",
              len(died) == 1 and died[0].get("last_event") == "stage_start"
              and died[0].get("last_ts") == OLD_STAGE["ts"], str(died))

BASE = datetime(2026, 1, 10, tzinfo=timezone.utc)


def at(secs: float) -> str:
    return (BASE + timedelta(seconds=secs)).isoformat()


def ev(t: float, kind: str, **fields: Any) -> Dict[str, Any]:
    return {"ts": at(t), "kind": kind, **fields}


without = [ev(0, "transition", status="running"),
           ev(100, "stage_start", stage="implement"),
           ev(300, "driver_start"),
           ev(300, "driver_died", stage="implement", last_event="stage_start", last_ts=at(100))]
with_answer = without[:2] + [ev(150, HUMAN_ANSWER, via="reply", stage="implement", status="running")] + without[2:]
plain_times = ticket_metrics.flow_times(without)
answered_times = ticket_metrics.flow_times(with_answer)
h.test_result("18 ticket_metrics gives the same active seconds with or without the human_answer row",
              plain_times.active_secs is not None and answered_times.active_secs == plain_times.active_secs,
              "without=%r with=%r" % (plain_times, answered_times))

h.summarize_and_exit()
