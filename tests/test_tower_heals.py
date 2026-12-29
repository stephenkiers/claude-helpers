#!/usr/bin/env python3
"""
Tests for scripts/tower/heals.py and the pieces around it (#786): the Needs you overlay, the epic sweep
throttle, `make_rule` refusals, the `epic sweep` lock, sibling precedence, and the flow detail fields the web
UI reads (`epic_group`, answered `options`).

Temporary TOWER_HOME, FLOW3_HOME and HOME; a fake gateway; no network and no model call.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-heals-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ.pop("FLOW3_CONFIG_HOME", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, context, epic_matcher, epic_rulings, repoconfig, siblings  # noqa: E402
from scripts.flow3.provider import OpenItem, Provider  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.tower import commands, heals, reader, server, tickets  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

h = Harness("Tower heals (#786)")
NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)


def check(name, ok, detail=""):
    h.test_result(name, bool(ok), str(detail))


def write_heals(repo, doc):
    path = TMP / "tower" / repo / "heals.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def set_paused(repo, paused):
    path = TMP / "tower" / repo / "control.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"paused": paused}))


class Gateway:
    def __init__(self, exit_code=0, dry_run=False):
        self.calls = []
        self.exit_code, self.dry_run = exit_code, dry_run

    def _res(self, *call):
        self.calls.append(call)
        return {"argv": [call[0]], "exit": None if self.dry_run else self.exit_code, "stdout": "", "stderr": "",
                "dry_run": self.dry_run}

    def epic_sweep(self, repo, epic):
        return self._res("epic_sweep", repo, epic)

    def epic_rule(self, repo, epic, text):
        return self._res("epic_rule", repo, epic, text)


@contextlib.contextmanager
def patched(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


# ---- overlay ---------------------------------------------------------------------------------------

def stop_item(issue, cls, since="2026-12-07T11:00:00+00:00"):
    return {"issue": issue, "cls": cls, "reason": "fake %s stop" % cls, "since": since, "flow": "%d-x-aaaa" % issue}


SNAP = {
    "stops": [stop_item(1, "limit"), stop_item(2, "limit"), stop_item(3, "runner")],
    "questions": [{"issue": 4, "since": "2026-12-07T10:00:00+00:00", "cards": [{"id": "q1"}], "flow": "4-x-aaaa"},
                  {"issue": 5, "since": "2026-12-07T10:30:00+00:00", "cards": [{"id": "q1"}], "flow": "5-x-aaaa"}],
}


def overlay_cases():
    repo = "ov"
    check("overlay: no heals.json leaves the snapshot as it is", heals.overlay(repo, SNAP, NOW) is SNAP)
    write_heals(repo, {"updated": NOW.isoformat(), "pending": [1], "exhausted": {"2": "limit"}, "stalled": [4]})
    got = heals.overlay(repo, SNAP, NOW)
    issues = [s["issue"] for s in got["stops"]]
    check("overlay: a pending stop is hidden while heals.json is fresh", 1 not in issues, got)
    two = next(s for s in got["stops"] if s["issue"] == 2)
    check("overlay: an exhausted stop says Tower will not retry", two["reason"].endswith(heals.EXHAUSTED_NOTE), two)
    three = next(s for s in got["stops"] if s["issue"] == 3)
    check("overlay: another class's stop is unchanged", three["reason"] == "fake runner stop", three)
    four = next((s for s in got["stops"] if s["issue"] == 4), None)
    check("overlay: a stalled ticket becomes a stop 'answered but not resumed'",
          four is not None and four["cls"] == "answered" and four["reason"].startswith("answered but not resumed")
          and four["cards"] == [], four)
    check("overlay: the stalled ticket leaves the questions", [q["issue"] for q in got["questions"]] == [5], got)
    check("overlay: stops stay ordered by since", [s["since"] for s in got["stops"]]
          == sorted(s["since"] for s in got["stops"]), got["stops"])
    check("overlay: the input snapshot is not changed", [s["issue"] for s in SNAP["stops"]] == [1, 2, 3]
          and SNAP["stops"][1]["reason"] == "fake limit stop")

    write_heals(repo, {"updated": (NOW - timedelta(seconds=heals.FRESH_SECS + 5)).isoformat(), "pending": [1]})
    got = heals.overlay(repo, SNAP, NOW)
    check("overlay: a stale heals.json hides nothing (no orchestrator ticking)",
          1 in [s["issue"] for s in got["stops"]], got)

    write_heals(repo, {"updated": NOW.isoformat(), "pending": [1]})
    set_paused(repo, True)
    got = heals.overlay(repo, SNAP, NOW)
    check("overlay: a paused repo hides nothing", 1 in [s["issue"] for s in got["stops"]], got)
    set_paused(repo, False)

    write_heals(repo, {"updated": NOW.isoformat(), "pending": "not a list", "stalled": {"x": 1}})
    got = heals.overlay(repo, SNAP, NOW)
    check("overlay: a malformed heals.json never raises", isinstance(got, dict) and "stops" in got, got)


# ---- sweep throttle --------------------------------------------------------------------------------

def sweep_throttle():
    repo = "sw"
    version = [3]
    unchecked = [["card"]]
    ledger = TMP / "ledger-sw" / "rulings.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("{}\n")
    fakes = dict(groups=lambda r: {1: 100, 2: 100}, group_doc=lambda r, e: {"repo": r, "id": "epic-%d" % e,
                                                                           "epic": e, "tickets": []},
                 epic_dir_path=lambda r, i: ledger.parent, read_rulings=lambda r, i: [],
                 ledger_version=lambda rows: version[0])
    with patched(epic_rulings, **fakes), patched(epic_matcher, unchecked=lambda g: unchecked[0]):
        gw = Gateway()
        doc = {}
        heals._sweep_epics(repo, doc, gw, NOW)
        check("sweep: one sweep per epic, not per ticket", gw.calls == [("epic_sweep", repo, 100)], gw.calls)
        heals._sweep_epics(repo, doc, gw, NOW + timedelta(seconds=5))
        check("sweep: not again within 30 seconds on the same ledger", len(gw.calls) == 1, gw.calls)
        version[0] = 4
        heals._sweep_epics(repo, doc, gw, NOW + timedelta(seconds=6))
        check("sweep: again at once when the ledger grew", len(gw.calls) == 2, gw.calls)
        heals._sweep_epics(repo, doc, gw, NOW + timedelta(seconds=6 + heals.SWEEP_EVERY_SECS))
        check("sweep: again after 30 seconds on the same ledger", len(gw.calls) == 3, gw.calls)
        unchecked[0] = []
        heals._sweep_epics(repo, doc, gw, NOW + timedelta(seconds=600))
        check("sweep: nothing unchecked, no sweep", len(gw.calls) == 3, gw.calls)

        unchecked[0] = ["card"]
        dry = Gateway(dry_run=True)
        doc2 = {}
        heals._sweep_epics(repo, doc2, dry, NOW)
        check("sweep: a dry run is not recorded as a sweep", doc2.get("sweeps") == {}, doc2)
        ledger.unlink()
        none = Gateway()
        heals._sweep_epics(repo, {}, none, NOW)
        check("sweep: no ledger file, no sweep", none.calls == [], none.calls)


# ---- make_rule -------------------------------------------------------------------------------------

def make_rule_refusals():
    for payload, why in (({"issue": 1, "epic": 100, "text": "  "}, "blank text"),
                         ({"issue": 1, "epic": "100", "text": "x"}, "epic not an integer"),
                         ({"issue": 1, "epic": 100, "text": "a\x01b"}, "a control character"),
                         ({"issue": 1, "epic": 100, "text": "x" * (commands.RULE_TEXT_MAX + 1)}, "too long"),
                         ({"issue": 1, "epic": 100}, "no text")):
        try:
            commands.validate("make_rule", payload)
            ok = False
        except ValueError:
            ok = True
        check("make_rule: validate refuses %s" % why, ok)
    try:
        commands.validate("make_rule", {"issue": 1, "epic": 100, "text": "Every wall\nis wood"})
        ok = True
    except ValueError as exc:
        ok = False
        print(exc)
    check("make_rule: a rule may span lines", ok)

    repo = "mr"
    gw = Gateway()
    o = Orchestrator(repo, TMP / "root", gw, cfg={"max_running": 1}, issue_states=lambda nums: {})
    group = {"repo": repo, "id": "epic-100", "epic": 100, "tickets": [{"issue": 1}]}
    with patched(heals, group_of=lambda r, i: group if i == 1 else None):
        out = o._make_rule("c1", {"issue": 2, "epic": 100, "text": "Use wood"})
        check("make_rule: refused for a ticket outside the epic's group", out.get("ok") is False and gw.calls == []
              and "not in epic #100" in str(out.get("error")), out)
        out = o._make_rule("c2", {"issue": 1, "epic": 200, "text": "Use wood"})
        check("make_rule: refused for another epic's number", out.get("ok") is False and gw.calls == [], out)
        out = o._make_rule("c3", {"issue": 1, "epic": 100, "text": "   "})
        check("make_rule: refused for blank text", out.get("ok") is False and gw.calls == [], out)
        o._make_rule("c4", {"issue": 1, "epic": 100, "text": " Use wood "})
        check("make_rule: sent to flow3 with the text trimmed", gw.calls == [("epic_rule", repo, 100, "Use wood")],
              gw.calls)
        receipt = json.loads((TMP / "tower" / repo / "receipts" / "c1.json").read_text())
        check("make_rule: a refusal still writes a receipt", receipt.get("ok") is False
              and receipt.get("kind") == "make_rule", receipt)


# ---- the epic sweep lock and siblings --------------------------------------------------------------

def sh(args, cwd):
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def make_repo(name):
    origin, clone = TMP / (name + "-origin.git"), TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    (clone / ".claude").mkdir()
    (clone / ".claude" / "flow.yaml").write_text('provider: "local"\ncheck:\n  full: "true"\n')
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    for n in range(1, 10):
        (issues / ("%d.md" % n)).write_text("# Wall %d\n\nBuild wall %d.\n" % (n, n))
    return clone


def call(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            rc = cli.main(argv)
        except SystemExit as exc:
            rc = exc.code
    return rc, out.getvalue()


class Items(Provider):
    name = "fake"

    def list_open(self, limit):
        return [OpenItem(number=n, title="Item %d" % n, kind="issue") for n in range(1, 10)]


def lock_and_siblings():
    proj = make_repo("yard")
    repo = repoconfig.repo_name(proj)
    tickets.add(repo, 3, "Item 3")
    tickets.add(repo, 5, "Item 5")
    tickets.add(repo, 6, "Item 6")
    tickets.add(repo, 1, "Item 1", requires=[3], related=[5])
    tickets.add(repo, 100, "Epic", requires=[1, 3, 5, 6], kind="epic")

    where = epic_rulings.epic_dir(repo, "epic-100")
    with nonblocking_flock(where / "sweep.lock"):
        rc, text = call(["epic", "sweep", repo, "100"])
    check("epic sweep: a second sweep while one holds the lock does nothing", rc == 0
          and "already running" in text, text)
    rc, text = call(["epic", "sweep", repo, "999"])
    check("epic sweep: refused for a number that is not a live epic", rc != 0 and "not a live epic" in text, text)

    flow = FlowDir.create(repo, 1, "Item 1", proj)
    ctx = context.build(flow)
    ctx.provider = Items()
    got = siblings.build(ctx, [])["issues"]

    def relation(n):
        return (got.get(str(n)) or {}).get("relation")

    check("siblings: a required ticket in the same epic is listed as requires", relation(3) == "requires", got)
    check("siblings: a related ticket in the same epic is listed as related", relation(5) == "related", got)
    check("siblings: an epic-only sibling is listed as epic", relation(6) == "epic", got)
    check("siblings: the ticket itself is not its own sibling", "1" not in got, got)
    check("siblings: the epic ticket is not a sibling by requiring this one",
          relation(100) not in ("required_by", "epic"), got)

    # flow detail: the group number and the answered options the web UI reads
    with (TMP / "flow3" / repo / "decisions.jsonl").open("a") as fh:
        fh.write(json.dumps({"flow": flow.name, "id": "q1", "ts": NOW.isoformat(), "stage": "plan",
                             "question": "Which wood?", "answer": "oak", "answer_text": "Oak",
                             "source": "epic:r1", "options": [{"id": "oak"}, {"id": "pine"}, "bad"]}) + "\n")
    detail = reader.flow_detail(repo, flow.name)
    answered = detail["answered_questions"]
    check("flow detail: an answered question carries its option ids",
          answered and answered[-1].get("options") == ["oak", "pine"], answered)
    app = server.TowerApp(8787, dist_dir=TMP / "no-dist")
    got_detail = app._flow({"repo": [repo], "flow": [flow.name]})
    check("flow detail: epic_group names the ticket's epic", got_detail.get("epic_group") == 100, got_detail)
    other = FlowDir.create(repo, 7, "Item 7", proj)
    got_detail = app._flow({"repo": [repo], "flow": [other.name]})
    check("flow detail: a ticket in no epic has no epic_group", got_detail.get("epic_group") is None, got_detail)


# ---- break-it regressions (the stop heal through real ticks) ---------------------------------------

class TickGateway(Gateway):
    def resume(self, repo, issue, priority=None, *, auto=False):
        return self._res("resume", repo, issue)

    def drive_answered(self, repo, issue, priority=None):
        return self._res("drive_answered", repo, issue)

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        return self._res("run_detached", issue)

    def named(self, name):
        return [c for c in self.calls if c[0] == name]


def real_now():
    return datetime.now(timezone.utc)


_STOPS = [0]


def real_stop(repo, issue, cls, age, resets_in=None):
    """The ticket's flow in a new stop of class ``cls`` that is ``age`` seconds old (as the parity tests do).
    ``resets_in``: the stop records a reset time this many seconds after the stop (``resets_at``)."""
    from scripts.flow3.types import FlowState
    flow = FlowDir.find(repo, issue) or FlowDir.create(repo, issue, "Ticket %d" % issue, TMP / "root")
    _STOPS[0] += 1
    flow.set_flow_state(FlowState(stage="plan", status="stopped"))
    path = flow.path / "stop.json"
    then = real_now().timestamp() - age
    record_ = {"cls": cls, "reason": "fake %s stop" % cls, "evidence": "", "resume_command": "resume"}
    if resets_in is not None:
        record_["resets_at"] = then + resets_in
    path.write_text(json.dumps(record_))
    flow.event("stop", cls=cls, reason="fake", stage="plan",
               ts=(real_now() - timedelta(seconds=10000 - _STOPS[0])).isoformat())
    os.utime(str(path), (then, then))
    return flow


def orch(repo, gw, max_running=3, issue_states=None):
    return Orchestrator(repo, TMP / "root", gw, cfg={"max_running": max_running},
                        issue_states=issue_states or (lambda nums: {n: "open" for n in nums}))


def heals_doc(repo):
    path = TMP / "tower" / repo / "heals.json"
    return json.loads(path.read_text()) if path.exists() else {}


def shown(repo, issue):
    snap = heals.overlay(repo, reader.snapshot(repo), real_now())
    return next((s for s in snap.get("stops") or [] if s.get("issue") == issue), None)


def failing_resume_is_shown_then_exhausted():
    repo, gw = "brk-fail", TickGateway(exit_code=1)
    real_stop(repo, 1, "limit", 901)
    o = orch(repo, gw)
    o.tick(real_now())
    doc = heals_doc(repo)
    check("failed resume: the stop is not left pending (never hidden while it fails)",
          1 not in doc.get("pending", []) and len(gw.named("resume")) == 1, (gw.calls, doc))
    check("failed resume: the stop shows in Needs you", shown(repo, 1) is not None)
    for _ in range(heals.MAX_FAILED + 2):
        o.tick(real_now())
    check("failed resume: retried at most MAX_FAILED times per stop", len(gw.named("resume")) == heals.MAX_FAILED,
          gw.calls)
    entry = shown(repo, 1)
    check("failed resume: then exhausted, and the reason says Tower will not retry",
          heals_doc(repo).get("exhausted", {}).get("1") == "limit"
          and heals.EXHAUSTED_NOTE in str((entry or {}).get("reason")), (heals_doc(repo), entry))

    repo, gw = "brk-raise", TickGateway()

    def boom(*a, **k):
        raise RuntimeError("gateway down")
    gw.resume = boom
    real_stop(repo, 1, "limit", 901)
    orch(repo, gw).tick(real_now())
    check("raising resume: counted as a failure and shown", heals_doc(repo).get("failed", {}).get("1", {})
          .get("count") == 1 and shown(repo, 1) is not None, heals_doc(repo))


def malformed_heals_json_keeps_healing():
    repo, gw = "brk-malformed", TickGateway()
    write_heals(repo, {"resumes": {"1": {"limit": "abc"}, "2": ["x"]}, "answered": {"1": {"k": {"count": "two"}}},
                       "failed": "nope", "inflight": ["x"], "sweeps": 7, "pending": "x"})
    real_stop(repo, 1, "limit", 901)
    try:
        sent = heals.run(repo, reader.snapshot(repo), tickets.load(repo) or [{"issue": 1, "state": "launched"}],
                         gw, real_now(), False, 3)
        ok = True
    except Exception as exc:
        ok, sent = False, exc
    check("malformed heals.json: run does not raise (healing never stops for good)", ok, sent)
    check("malformed heals.json: the stop is still resumed and the file rewritten clean",
          len(gw.named("resume")) == 1 and heals_doc(repo).get("resumes", {}).get("1", {}).get("limit")
          and isinstance(heals_doc(repo).get("failed"), dict), (gw.calls, heals_doc(repo)))


def overlay_hides_only_the_judged_stop():
    repo = "brk-overlay"
    snap = {"stops": [stop_item(1, "runner", since="2026-12-07T11:30:00+00:00")], "questions": []}
    write_heals(repo, {"updated": NOW.isoformat(), "pending": [1],
                       "pending_stops": {"1": "1-x-aaaa@2026-12-07T11:00:00+00:00"}})
    got = heals.overlay(repo, snap, NOW)
    check("overlay: a newer stop of a pending issue is shown", [s["issue"] for s in got["stops"]] == [1], got)
    write_heals(repo, {"updated": NOW.isoformat(), "pending": [1],
                       "pending_stops": {"1": "1-x-aaaa@2026-12-07T11:30:00+00:00"}})
    got = heals.overlay(repo, snap, NOW)
    check("overlay: the very stop judged pending is hidden", got["stops"] == [], got)


def with_lookup(repo):
    """Registry rows that make the tick run its issue-state lookup (an epic's own state is looked up)."""
    tickets.add(repo, 1, "Ticket 1")
    tickets.add(repo, 50, "Epic", requires=[1], kind="epic")


def stop_changed_mid_tick_is_not_resumed():
    repo, gw = "brk-midtick", TickGateway()
    real_stop(repo, 1, "limit", 901)
    with_lookup(repo)

    def human_resumes(nums):
        from scripts.flow3.types import FlowState
        flow = FlowDir.find(repo, 1)
        flow.set_flow_state(FlowState(stage="plan", status="running"))
        (flow.path / "stop.json").unlink()
        return {n: "open" for n in nums}
    orch(repo, gw, issue_states=human_resumes).tick(real_now())
    check("mid-tick: a stop a human resumed during the issue lookup is not resumed again",
          gw.named("resume") == [] and not heals_doc(repo).get("resumes", {}).get("1"), (gw.calls, heals_doc(repo)))

    repo, gw = "brk-midtick2", TickGateway()
    real_stop(repo, 1, "limit", 901)
    with_lookup(repo)

    def restops(nums):
        real_stop(repo, 1, "limit", 901)  # stopped again: a new stop.json
        return {n: "open" for n in nums}
    orch(repo, gw, issue_states=restops).tick(real_now())
    check("mid-tick: a stop replaced during the lookup is not resumed on the old stamp",
          gw.named("resume") == [], (gw.calls, heals_doc(repo)))


def inflight_send_holds_its_slot():
    repo, gw = "brk-inflight", TickGateway()
    real_stop(repo, 1, "limit", 901)
    real_stop(repo, 2, "limit", 901)
    o = orch(repo, gw, max_running=1)
    t = real_now()
    o.tick(t)
    check("inflight: one slot, one resume", len(gw.named("resume")) == 1, gw.calls)
    o.tick(t + timedelta(seconds=5))  # the detached resume has not flipped the flow to running yet
    check("inflight: the next tick does not overshoot max_running", len(gw.named("resume")) == 1, gw.calls)
    o.tick(t + timedelta(seconds=heals.INFLIGHT_SECS + 1))
    check("inflight: the slot frees once the window passes", len(gw.named("resume")) == 2, gw.calls)


def sweep_skips_a_ticket_that_left_the_group():
    repo = "brk-member"
    FlowDir.create(repo, 1, "Ticket 1", TMP / "root")
    doc = {"repo": repo, "id": "epic-100", "epic": 100, "tickets": [{"issue": 1}]}
    seen = {"ctx": 0, "apply": 0}

    def build_ctx(flow):
        seen["ctx"] += 1
        return object()

    def apply_epic(*a, **k):
        seen["apply"] += 1
        return {"answered": [], "complete": False}

    answers = []

    def group_of(r, i):
        return {"id": answers.pop(0) if len(answers) > 1 else answers[0]}

    from scripts.flow3 import questions
    fakes = dict(unchecked=lambda d: [1], read_rulings=lambda r, i: [{}], ledger_version=lambda rows: 1,
                 active_rulings=lambda rows: [], group_of=group_of, _mode=lambda ctx: "apply")
    with patched(epic_matcher, **fakes), patched(questions, apply_epic=apply_epic):
        answers[:] = ["epic-100"]
        epic_matcher.sweep(doc, build_ctx, lambda *a: None)
        check("sweep member: a ticket still in the group is applied", seen == {"ctx": 1, "apply": 1}, seen)
        seen.update(ctx=0, apply=0)
        answers[:] = ["epic-200"]
        epic_matcher.sweep(doc, build_ctx, lambda *a: None)
        check("sweep member: a ticket now in another epic is skipped", seen == {"ctx": 0, "apply": 0}, seen)
        answers[:] = ["epic-100", "epic-200"]
        epic_matcher.sweep(doc, build_ctx, lambda *a: None)
        check("sweep member: a ticket that left while the matcher ran takes no ruling", seen["apply"] == 0, seen)


def resume_due_at_table():
    """The pure rule: a later, plausible reset time moves a limit stop's first resume; nothing else does."""
    t0, cool, slack = 1_000_000.0, heals.COOLOFF_SECS["limit"], heals.RESET_SLACK_SECS
    week = heals.RESET_HORIZON_SECS
    cases = [
        ("limit, no reset time: the cool-off", "limit", None, t0 + cool),
        ("limit, reset 3 h ahead: the reset plus slack", "limit", t0 + 3 * 3600, t0 + 3 * 3600 + slack),
        ("limit, reset inside the cool-off: the cool-off", "limit", t0 + 60, t0 + cool),
        ("limit, reset exactly at the cool-off's end: the cool-off", "limit", t0 + cool, t0 + cool),
        ("limit, reset already past: the cool-off", "limit", t0 - 3600, t0 + cool),
        ("limit, reset exactly 7 days on: the reset plus slack", "limit", t0 + week, t0 + week + slack),
        ("limit, reset over 7 days on: treated as unknown", "limit", t0 + week + 1, t0 + cool),
        ("merge-contended ignores a reset time", "merge-contended", t0 + 3 * 3600,
         t0 + heals.COOLOFF_SECS["merge-contended"]),
        ("merge-contended, no reset time: its cool-off", "merge-contended", None,
         t0 + heals.COOLOFF_SECS["merge-contended"]),
    ]
    for name, cls, resets_at, want in cases:
        got = heals.resume_due_at(cls, t0, resets_at)
        check("resume_due_at: %s" % name, got == want, (got, want))


def limit_stop_waits_for_its_reset_time():
    repo, gw = "brk-reset", TickGateway()
    real_stop(repo, 1, "limit", 960, resets_in=3 * 3600)
    o = orch(repo, gw)
    t = real_now()
    o.tick(t)
    doc = heals_doc(repo)
    check("reset time: a limit stop 16 minutes old with a reset 3 h on is not resumed",
          gw.named("resume") == [] and 1 in doc.get("pending", []), (gw.calls, doc))
    check("reset time: while it waits it is not shown as needing the human", shown(repo, 1) is None,
          shown(repo, 1))
    o.tick(t + timedelta(seconds=3 * 3600 - 960 + heals.RESET_SLACK_SECS - 5))
    check("reset time: still not resumed just before the reset plus slack", gw.named("resume") == [], gw.calls)
    o.tick(t + timedelta(seconds=3 * 3600 - 960 + heals.RESET_SLACK_SECS + 5))
    check("reset time: resumed once the reset plus slack has passed", len(gw.named("resume")) == 1,
          (gw.calls, heals_doc(repo)))

    repo, gw = "brk-reset-none", TickGateway()
    real_stop(repo, 1, "limit", 840)
    o = orch(repo, gw)
    t = real_now()
    o.tick(t)
    check("no reset time: not resumed at 14 minutes", gw.named("resume") == [], gw.calls)
    o.tick(t + timedelta(seconds=61))
    check("no reset time: resumed at 15 minutes as before", len(gw.named("resume")) == 1, gw.calls)

    repo, gw = "brk-reset-past", TickGateway()
    real_stop(repo, 1, "limit", 901, resets_in=-60)
    orch(repo, gw).tick(real_now())
    check("past reset time: resumed after the cool-off as before", len(gw.named("resume")) == 1, gw.calls)

    repo, gw = "brk-reset-mc", TickGateway()
    real_stop(repo, 1, "merge-contended", 121, resets_in=3 * 3600)
    orch(repo, gw).tick(real_now())
    check("merge-contended: resumed after its 2-minute cool-off, a reset time notwithstanding",
          len(gw.named("resume")) == 1, gw.calls)


def dependency_stop_waits_for_its_issue():
    repo, gw = "brk-dep", TickGateway()
    flow = real_stop(repo, 1, "dependency", 3600)
    path = flow.path / "stop.json"
    mtime = path.stat().st_mtime
    doc = json.loads(path.read_text())
    doc["reason"] = "issue #1 depends on #40, which is not merged yet (state: open)"
    path.write_text(json.dumps(doc))
    os.utime(str(path), (mtime, mtime))
    states, asked = {40: "open"}, []

    def lookup(nums):
        asked.append(list(nums))
        return {n: states.get(n, "open") for n in nums}
    o = orch(repo, gw, issue_states=lookup)
    tickets.add(repo, 1, "Ticket 1")
    for _ in range(3):
        o.tick(real_now())
    check("dependency: the issue it waits on is looked up", all(40 in a for a in asked) and asked, asked)
    check("dependency: not resumed while that issue is open, and still shown as waiting",
          gw.named("resume") == [] and shown(repo, 1) is not None, (gw.calls, heals_doc(repo)))
    states[40] = "closed"
    o.tick(real_now())
    o.tick(real_now())
    check("dependency: resumed once when that issue is closed", len(gw.named("resume")) == 1,
          (gw.calls, heals_doc(repo)))


for fn in (dependency_stop_waits_for_its_issue, resume_due_at_table, limit_stop_waits_for_its_reset_time, overlay_cases, sweep_throttle, make_rule_refusals, lock_and_siblings,
           failing_resume_is_shown_then_exhausted, malformed_heals_json_keeps_healing,
           overlay_hides_only_the_judged_stop, stop_changed_mid_tick_is_not_resumed, inflight_send_holds_its_slot,
           sweep_skips_a_ticket_that_left_the_group):
    try:
        fn()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        check("%s: ran to the end" % fn.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
