#!/usr/bin/env python3
"""
Spec-blind tests for Tower's fleet parity (#786): the fleet's bounded self-healing as Tower orchestrator
ticks, answers reused across the tickets of one epic, stated epic rules, and the sibling set.

Temporary TOWER_HOME, FLOW3_HOME and HOME; a fake gateway; the fake claude binary as the matcher.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="tower-parity-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)
for _name in ("FLOW3_STAGES", "FLOW3_CONFIG_HOME"):
    os.environ.pop(_name, None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, context, detach, epic_rulings, questions, repoconfig, siblings  # noqa: E402
from scripts.flow3.provider import OpenItem, Provider  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, StageResult  # noqa: E402
from scripts.tower import commands, server, tickets  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

h = Harness("Tower fleet parity (#786)")

LAUNCHED = []
_gone = subprocess.Popen(["true"])
_gone.wait()


def record_launch(args, log):
    LAUNCHED.append(list(args))
    return _gone.pid


detach.launch_detached = record_launch


def scenario(name, fn):
    try:
        fn()
    except Exception as exc:  # a missing feature fails its scenario, not the whole file
        h.test_result("%s: ran to the end" % name, False, "%s: %s" % (type(exc).__name__, exc))


def check(name, ok, detail=""):
    h.test_result(name, bool(ok), str(detail))


def now():
    return datetime.now(timezone.utc)


# ---- fake gateway and tower helpers --------------------------------------------------------------

class FakeGateway:
    def __init__(self, exit_code=0, dry_run=False):
        self.calls = []
        self.exit_code = exit_code
        self.dry_run = dry_run

    def _result(self, name, *args):
        self.calls.append((name,) + args)
        return {"argv": [name], "exit": None if self.dry_run else self.exit_code, "stdout": "", "stderr": "",
                "dry_run": self.dry_run}

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        return self._result("run_detached", issue)

    def resume(self, repo, issue, priority=None):
        return self._result("resume", repo, issue)

    def drive_answered(self, repo, issue, priority=None):
        return self._result("drive_answered", repo, issue)

    def reply(self, *a, **k):
        return self._result("reply")

    def answer_option(self, *a, **k):
        return self._result("answer_option")

    def merge(self, *a, **k):
        return self._result("merge")

    def epic_sweep(self, repo, epic_issue):
        return self._result("epic_sweep", repo, epic_issue)

    def epic_rule(self, repo, epic_issue, text):
        return self._result("epic_rule", repo, epic_issue, text)

    def named(self, name):
        return [c for c in self.calls if c[0] == name]


def orch(repo, gateway, max_running=3):
    return Orchestrator(repo, TMP / "root", gateway, cfg={"max_running": max_running},
                        issue_states=lambda nums: {n: "open" for n in nums})


def heals(repo):
    path = TMP / "tower" / repo / "heals.json"
    return json.loads(path.read_text()) if path.exists() else {}


def needs_entry(repo, issue):
    app = server.TowerApp(8787, dist_dir=TMP / "no-dist")
    snap = app.snapshot()
    for e in snap["needs"].get("entries") or []:
        if e.get("repo") == repo and e.get("issue") == issue:
            return e
    return None


_STOPS = [0]


def stop(repo, issue, cls, age):
    """Put the ticket's flow into a new stop of class `cls` that is `age` seconds old."""
    flow = FlowDir.find(repo, issue) or FlowDir.create(repo, issue, "Ticket %d" % issue, TMP / "root")
    _STOPS[0] += 1
    ts = (now() - timedelta(seconds=10000 - _STOPS[0])).isoformat()
    flow.set_flow_state(FlowState(stage="plan", status="stopped"))
    path = flow.path / "stop.json"
    path.write_text(json.dumps({"cls": cls, "reason": "fake %s stop" % cls, "evidence": "",
                                "resume_command": "resume"}))
    flow.event("stop", cls=cls, reason="fake %s stop" % cls, stage="plan", ts=ts)
    then = now().timestamp() - age
    os.utime(str(path), (then, then))
    return flow


def resumed(repo, issue):
    """Someone's resume took effect: the flow runs again."""
    flow = FlowDir.find(repo, issue)
    flow.set_flow_state(FlowState(stage="plan", status="running"))
    (flow.path / "stop.json").unlink()


# ---- stop heals (docs/tower/USING.md "Self-healing") -------------------------------------------------

def limit_after_15_minutes():
    repo, gw = "limit-repo", FakeGateway()
    o = orch(repo, gw)
    stop(repo, 1, "limit", 840)
    o.tick(now())
    check("limit: not resumed before 15 minutes", gw.named("resume") == [], gw.calls)
    check("limit: listed pending while the retry is due", 1 in heals(repo).get("pending", []), heals(repo))
    check("limit: a pending stop is hidden from Needs you", needs_entry(repo, 1) is None, needs_entry(repo, 1))
    path = FlowDir.find(repo, 1).path / "stop.json"
    then = now().timestamp() - 901
    os.utime(str(path), (then, then))
    o.tick(now())
    check("limit: resumed after 15 minutes", gw.named("resume") == [("resume", repo, 1)], gw.calls)
    o.tick(now())
    check("limit: the same stop is resumed only once", len(gw.named("resume")) == 1, gw.calls)


def merge_contended_after_2_minutes():
    repo, gw = "contended-repo", FakeGateway()
    o = orch(repo, gw)
    stop(repo, 1, "merge-contended", 100)
    o.tick(now())
    check("merge-contended: not resumed before 2 minutes", gw.named("resume") == [], gw.calls)
    check("merge-contended: hidden while pending", needs_entry(repo, 1) is None)
    stop(repo, 1, "merge-contended", 121)
    o.tick(now())
    check("merge-contended: resumed after 2 minutes", len(gw.named("resume")) == 1, gw.calls)


def twice_per_class():
    repo, gw = "twice-repo", FakeGateway()
    o = orch(repo, gw)
    for n in (1, 2):
        stop(repo, 1, "limit", 901)
        o.tick(now())
        check("twice: limit stop %d gets its own resume" % n, len(gw.named("resume")) == n, gw.calls)
        resumed(repo, 1)  # also what a hand resume looks like; it must not reset the count
        o.tick(now())
    stop(repo, 1, "limit", 901)
    o.tick(now())
    check("twice: the third limit stop is not resumed (a resume in between does not reset)",
          len(gw.named("resume")) == 2, gw.calls)
    check("twice: the third stop is recorded as exhausted", heals(repo).get("exhausted", {}).get("1") == "limit",
          heals(repo))
    entry = needs_entry(repo, 1)
    check("twice: the third stop is shown in Needs you", entry is not None and entry.get("kind") == "stop", entry)
    check("twice: it says Tower retried and will not again",
          "Tower retried and will not again." in str((entry or {}).get("reason")), entry)
    for n in (3, 4):
        stop(repo, 1, "merge-contended", 121)
        o.tick(now())
        check("twice: merge-contended is counted apart from limit (resume %d)" % n, len(gw.named("resume")) == n,
              gw.calls)
    stop(repo, 1, "merge-contended", 121)
    o.tick(now())
    check("twice: the third merge-contended stop is yours", len(gw.named("resume")) == 4, gw.calls)


def hand_resume_not_counted():
    repo, gw = "hand-repo", FakeGateway()
    o = orch(repo, gw)
    stop(repo, 1, "limit", 10)
    o.tick(now())
    resumed(repo, 1)  # by hand, before Tower's cool-off ran out
    for _ in range(2):
        stop(repo, 1, "limit", 901)
        o.tick(now())
        resumed(repo, 1)
    check("hand resume: it is not counted against the two", len(gw.named("resume")) == 2, gw.calls)


def other_classes_never_retried():
    repo, gw = "runner-repo", FakeGateway()
    o = orch(repo, gw)
    stop(repo, 1, "runner", 5000)
    o.tick(now())
    check("runner: never retried", gw.named("resume") == [], gw.calls)
    check("runner: shown in Needs you at once", needs_entry(repo, 1) is not None)
    check("runner: heals.json is written with the tick's stamp", bool(heals(repo).get("updated")), heals(repo))


def pause_dry_failure_and_staleness():
    repo, gw = "paused-repo", FakeGateway()
    o = orch(repo, gw)
    stop(repo, 1, "limit", 901)
    commands.submit(repo, "pause", {"paused": True})
    o.tick(now())
    check("paused: nothing is sent", gw.named("resume") == [], gw.calls)
    check("paused: nothing is listed pending", heals(repo).get("pending", []) == [] and bool(heals(repo)),
          heals(repo))
    check("paused: the stop shows in Needs you", needs_entry(repo, 1) is not None)

    repo, dry = "dry-repo", FakeGateway(dry_run=True)
    stop(repo, 1, "limit", 901)
    orch(repo, dry).tick(now())
    check("dry run: no resume is recorded", bool(heals(repo)) and not heals(repo).get("resumes", {}).get("1"),
          heals(repo))

    repo, bad = "failing-repo", FakeGateway(exit_code=1)
    stop(repo, 1, "limit", 901)
    o = orch(repo, bad)
    o.tick(now())
    o.tick(now())
    check("failed send: not recorded, so it is tried again",
          len(bad.named("resume")) == 2 and not heals(repo).get("resumes", {}).get("1", {}).get("limit"),
          (bad.calls, heals(repo)))

    repo, gw = "stale-repo", FakeGateway()
    stop(repo, 1, "limit", 10)
    orch(repo, gw).tick(now())
    path = TMP / "tower" / repo / "heals.json"
    doc = json.loads(path.read_text()) if path.exists() else {}
    check("staleness: hidden while heals.json is fresh", needs_entry(repo, 1) is None)
    doc["updated"] = (now() - timedelta(seconds=300)).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))
    check("staleness: shown again once heals.json is older than 120s", needs_entry(repo, 1) is not None)


def slots():
    repo, gw = "slots-repo", FakeGateway()
    stop(repo, 1, "limit", 901)
    stop(repo, 2, "limit", 901)
    orch(repo, gw, max_running=1).tick(now())
    check("max_running: one slot, one resume", len(gw.named("resume")) == 1, gw.calls)

    repo, gw = "slots-launch-repo", FakeGateway()
    stop(repo, 1, "limit", 901)
    tickets.add(repo, 2, "Queued", "normal")
    orch(repo, gw, max_running=1).tick(now())
    check("max_running: a heal and a launch never take the same slot",
          len(gw.named("resume")) + len(gw.named("run_detached")) == 1, gw.calls)


# ---- answered but not resumed --------------------------------------------------------------------

def answered_flow(repo, issue, answered_at):
    flow = FlowDir.create(repo, issue, "Ticket %d" % issue, TMP / "root")
    flow.set_flow_state(FlowState(stage="plan", status="waiting_human"))
    batch = {"stage": "plan", "created": (now() - timedelta(seconds=600)).isoformat(), "status": "open",
             "cards": [{"id": "q1", "decision": "Which?", "status": "answered",
                        "answer": {"question_id": "q1", "option_id": "a", "text": "A", "source": "human"},
                        "options": [{"id": "a", "label": "A"}]}]}
    if answered_at is not None:
        batch["answered_at"] = answered_at.isoformat()
    (flow.path / "questions.json").write_text(json.dumps(batch))
    flow.event("start", note="fake")
    return flow


def answered_not_resumed():
    repo, gw = "answered-repo", FakeGateway()
    o = orch(repo, gw)
    t0 = now() - timedelta(seconds=125)
    flow = answered_flow(repo, 1, t0)
    before = (flow.path / "questions.json").read_text(), (flow.path / "state.json").read_text()
    o.tick(t0 + timedelta(seconds=30))
    check("answered: nothing sent within 60s", gw.named("drive_answered") == [], gw.calls)
    o.tick(t0 + timedelta(seconds=61))
    check("answered: driven after 60s", gw.named("drive_answered") == [("drive_answered", repo, 1)], gw.calls)
    o.tick(t0 + timedelta(seconds=90))
    check("answered: the next try waits 60s from the last send", len(gw.named("drive_answered")) == 1, gw.calls)
    o.tick(t0 + timedelta(seconds=123))
    check("answered: driven a second time", len(gw.named("drive_answered")) == 2, gw.calls)
    check("answered: not yet stalled right after the second", 1 not in heals(repo).get("stalled", []), heals(repo))
    o.tick(t0 + timedelta(seconds=185))
    check("answered: at most twice per batch", len(gw.named("drive_answered")) == 2, gw.calls)
    check("answered: then listed as stalled", 1 in heals(repo).get("stalled", []), heals(repo))
    entry = needs_entry(repo, 1)
    check("answered: surfaced in Needs you as a stop saying answered but not resumed",
          entry is not None and entry.get("kind") == "stop"
          and "answered but not resumed" in str(entry.get("reason")), entry)
    check("answered: Tower writes no flow state",
          before == ((flow.path / "questions.json").read_text(), (flow.path / "state.json").read_text()))


def answered_guards():
    repo, gw = "answered-mtime-repo", FakeGateway()
    flow = answered_flow(repo, 1, None)
    then = now().timestamp() - 61
    os.utime(str(flow.path / "questions.json"), (then, then))
    o = orch(repo, gw)
    with nonblocking_flock(flow.path / ".run.lock"):
        o.tick(now())
    check("answered: nothing sent while a driver is running", gw.named("drive_answered") == [], gw.calls)
    o.tick(now())
    check("answered: without answered_at the questions.json mtime is used", len(gw.named("drive_answered")) == 1,
          gw.calls)

    repo, gw = "answered-open-repo", FakeGateway()
    flow = answered_flow(repo, 1, now() - timedelta(seconds=300))
    doc = json.loads((flow.path / "questions.json").read_text())
    doc["cards"].append({"id": "q2", "decision": "And?", "status": "open", "answer": None, "options": []})
    (flow.path / "questions.json").write_text(json.dumps(doc))
    orch(repo, gw).tick(now())
    check("answered: a batch with an open card is not driven",
          bool(heals(repo)) and gw.named("drive_answered") == [], (gw.calls, heals(repo)))


# ---- answers reused across one epic --------------------------------------------------------------

def sh(args, cwd):
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def make_repo(name, extra_yaml="", outside_yaml=None):
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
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
    (clone / ".claude" / "flow.yaml").write_text('provider: "local"\ncheck:\n  full: "true"\n' + extra_yaml)
    if outside_yaml is not None:
        # Trust-widening values (epic_answers "apply") count only from the outside file.
        repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
        repoconfig.external_config_file(clone).write_text(outside_yaml)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    for n in range(1, 10):
        (issues / ("%d.md" % n)).write_text("# Wall %d\n\nBuild wall %d.\n" % (n, n))
    return clone


ASK = {}


def question(issue, kind="architecture"):
    return {"id": "q%d" % issue, "kind": kind, "reversible": True, "themes": ["building-materials"],
            "question": "What is wall %d built from?" % issue,
            "context": "While planning wall %d in src/wall.py the step needs the material." % issue,
            "risk": "the wall is rebuilt if this is wrong",
            "options": [{"id": "wood", "label": "Wood", "consequence": "A timber frame"},
                        {"id": "brick", "label": "Brick", "consequence": "A brick wall"}],
            "recommended": "wood"}


def _stage(stage):
    def run(ctx):
        issue = int(ctx.flow.get("issue"))
        if stage == "plan" and issue in ASK:
            _, cards = questions.resolve(ctx, stage, [ASK[issue]])
            if cards:
                return StageResult("needs_human")
        return StageResult("done", {"fix_needed": False} if stage == "review" else {})
    return run


STAGES = {name: _stage(name) for name in
          ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")}


def call(argv, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    old = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv, stages=STAGES)
            except SystemExit as exc:
                rc = exc.code
    finally:
        sys.stdin = old
    return rc, out.getvalue() + err.getvalue()


def epic_cli(verb, repo, number, *rest):
    """The contract allows `epic <verb>` or `epic-<verb>`."""
    rc, text = call(["epic", verb, repo, str(number)] + list(rest))
    if "invalid choice: 'epic'" in text:
        rc, text = call(["epic-" + verb, repo, str(number)] + list(rest))
    return rc, text


def script(calls):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def match(label):
    return {"role": "epic_matcher", "label": label,
            "output": {"ruling_id": "R1", "option_id": "wood", "confidence": "high", "reason": "same material"}}


def matcher_labels():
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r.get("label") for r in rows if r.get("role") == "epic_matcher"]


def cards(repo, issue):
    flow = FlowDir.find(repo, issue)
    return json.loads((flow.path / "questions.json").read_text())["cards"]


def ledger(repo, number):
    path = TMP / "flow3" / repo / "epics" / ("epic-%d" % number) / "rulings.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def doctor(proj):
    rc, text = call(["doctor", "--repo-root", str(proj)])
    if rc != 0:
        raise AssertionError("fixture: doctor failed: %s" % text)


def park(proj, issue, kind="architecture"):
    ASK[issue] = question(issue, kind)
    rc, text = call(["run", str(issue), "--repo-root", str(proj), "--title", "Wall %d" % issue])
    repo = repoconfig.repo_name(proj)
    flow = FlowDir.find(repo, issue)
    status = flow.flow_state().status if flow else "missing (rc %s)" % rc
    if status != "waiting_human":
        raise AssertionError("fixture: #%d is %s, not parked: %s" % (issue, status, text))


def reuse_in_suggest_mode():
    proj = make_repo("house")
    repo = repoconfig.repo_name(proj)
    script([])
    doctor(proj)
    for n in (1, 2, 3):
        park(proj, n)
    tickets.add(repo, 100, "Epic", requires=[1, 2, 4], kind="epic")

    def numbers(group):
        return sorted(t["issue"] for t in group.get("tickets") or [])

    group_of = getattr(epic_rulings, "group_of", lambda *a: "missing: epic_rulings.group_of")
    group = group_of(repo, 1)
    check("group: the tickets one epic ticket requires", isinstance(group, dict) and group.get("id") == "epic-100"
          and group.get("epic") == 100 and group.get("repo") == repo and numbers(group) == [1, 2, 4], group)
    check("group: a ticket outside the epic has none", group_of(repo, 3) is None)
    tickets.add(repo, 200, "Later epic", requires=[1], kind="epic")
    check("group: a ticket in several epics uses the lowest-numbered",
          isinstance(group_of(repo, 1), dict) and group_of(repo, 1).get("epic") == 100)

    LAUNCHED[:] = []
    rc, text = call(["answer", "1", "--repo", repo], stdin="q1: wood\n")
    rows = ledger(repo, 100)
    check("ruling: an answer in one epic ticket is written to the epic's ledger",
          rc == 0 and len(rows) == 1 and rows[0].get("issue") == 1 and rows[0].get("answer") == "wood", (rows, text))

    gw = FakeGateway()
    orch(repo, gw).tick(now())
    check("sweep: the tick starts a sweep for the epic with unchecked cards",
          gw.named("epic_sweep") == [("epic_sweep", repo, 100)], gw.calls)
    commands.submit(repo, "pause", {"paused": True})
    paused = FakeGateway()
    orch(repo, paused).tick(now())
    check("sweep: not while paused", paused.named("epic_sweep") == [] and bool(heals(repo)), paused.calls)
    commands.submit(repo, "pause", {"paused": False})

    script([match("q2"), match("q3")])
    rc, text = epic_cli("sweep", repo, 100)
    two, three = cards(repo, 2)[0], cards(repo, 3)[0]
    check("reuse: the answer is suggested on the sibling's matching card",
          rc == 0 and (two.get("earlier") or {}).get("ruling_id") == "R1"
          and two["earlier"].get("option_id") == "wood", (rc, text, two.get("earlier")))
    check("reuse: suggest is the default, so the card stays open", two.get("status") == "open", two.get("status"))
    check("reuse: never on a ticket outside the epic",
          rc == 0 and not three.get("earlier") and "q3" not in matcher_labels(), (three.get("earlier"),
                                                                                 matcher_labels()))
    quiet = FakeGateway()
    orch(repo, quiet).tick(now())
    check("sweep: nothing unchecked, no sweep", rc == 0 and quiet.named("epic_sweep") == [], quiet.calls)

    script([match("q4"), match("q5")])
    park(proj, 4)
    park(proj, 5)
    check("reuse: a sibling that asks later gets the suggestion on its new card",
          (cards(repo, 4)[0].get("earlier") or {}).get("ruling_id") == "R1", cards(repo, 4)[0])
    check("reuse: an outside ticket that asks later gets none",
          not cards(repo, 5)[0].get("earlier") and "q5" not in matcher_labels(), matcher_labels())

    # ---- stated rules ----
    before = len(ledger(repo, 100))
    rc, text = epic_cli("rule", repo, 100, "Every wall is wood")
    rows = ledger(repo, 100)
    check("rule: the flow3 command writes a stated rule to the epic ledger",
          rc == 0 and len(rows) == before + 1 and rows[-1].get("source") == "stated"
          and rows[-1].get("answer_text") == "Every wall is wood", (rc, text, rows))

    gw = FakeGateway()
    try:
        cid = commands.submit(repo, "make_rule", {"issue": 2, "epic": 100, "text": "Use wood"})
    except ValueError as exc:
        cid = "refused"
        check("make_rule: the command kind exists", False, exc)
    orch(repo, gw).tick(now())
    check("make_rule: the orchestrator sends it to flow3", gw.named("epic_rule") == [("epic_rule", repo, 100,
                                                                                      "Use wood")], gw.calls)
    receipt = TMP / "tower" / repo / "receipts" / ("%s.json" % cid)
    check("make_rule: it leaves a receipt", receipt.exists()
          and json.loads(receipt.read_text()).get("ok") is True, receipt)

    for label, payload in (("a ticket outside the epic", {"issue": 3, "epic": 100, "text": "Use wood"}),
                           ("blank text", {"issue": 2, "epic": 100, "text": "   "})):
        gw = FakeGateway()
        try:
            commands.submit(repo, "make_rule", payload)
            problem = ""
        except ValueError as exc:
            problem = str(exc) if "unknown command kind" in str(exc) else ""
        orch(repo, gw).tick(now())
        check("make_rule: refused for %s" % label, not problem and gw.named("epic_rule") == [], problem or gw.calls)

    app = server.TowerApp(8787, dist_dir=TMP / "no-dist")
    status, _, body = app.handle("POST", "/api/command",
                                 {"Host": "127.0.0.1:8787", "X-Tower-Token": app.token},
                                 json.dumps({"repo": repo, "kind": "make_rule",
                                             "payload": {"issue": 2, "epic": 100, "text": "Use wood"}}).encode())
    check("make_rule: the command API accepts the kind (409: only the orchestrator is missing)", status == 409,
          (status, body))


def sweep_respects_throttle():
    """F11: sweep respects the SWEEP_EVERY_SECS throttle or clears sweeps cache."""
    proj = make_repo("throttle-test")
    repo = repoconfig.repo_name(proj)
    script([])
    doctor(proj)
    for n in (1, 2):
        park(proj, n)
    tickets.add(repo, 100, "Epic", requires=[1, 2], kind="epic")
    call(["answer", "1", "--repo", repo], stdin="q1: wood\n")

    # First orchestrator tick should trigger a sweep
    gw1 = FakeGateway()
    orch(repo, gw1).tick(now())
    check("throttle: first tick triggers epic_sweep", len(gw1.named("epic_sweep")) == 1, gw1.calls)

    # Second tick within throttle period should not trigger another sweep
    gw2 = FakeGateway()
    orch(repo, gw2).tick(now())
    check("throttle: second tick within throttle does not sweep again", len(gw2.named("epic_sweep")) == 0,
          gw2.calls)

    # Paused state should block sweep
    commands.submit(repo, "pause", {"paused": True})
    gw3 = FakeGateway()
    orch(repo, gw3).tick(now())
    check("throttle: paused blocks sweep", len(gw3.named("epic_sweep")) == 0, gw3.calls)

    commands.submit(repo, "pause", {"paused": False})
    gw4 = FakeGateway()
    orch(repo, gw4).tick(now())
    check("throttle: unpaused still respects throttle", len(gw4.named("epic_sweep")) == 0, gw4.calls)


def sweep_answer_only_flag():
    """Human ruling: epic sweep --answer-only answers cards but launches nothing, works with --detach."""
    proj = make_repo("answer-only-test", outside_yaml='provider: "local"\ncheck:\n  full: "true"\nquestions:\n  epic_answers: "apply"\n')
    repo = repoconfig.repo_name(proj)
    script([])
    doctor(proj)
    park(proj, 1)
    park(proj, 2)
    tickets.add(repo, 100, "Epic", requires=[1, 2], kind="epic")
    call(["answer", "1", "--repo", repo], stdin="q1: wood\n")
    script([match("q2")])

    LAUNCHED[:] = []
    # Run sweep with --answer-only flag
    rc, text = epic_cli("sweep", repo, 100, "--answer-only")
    check("answer-only: command succeeds", rc == 0, (rc, text))
    check("answer-only: does not launch detached drivers", len(LAUNCHED) == 0, LAUNCHED)
    card2 = cards(repo, 2)[0]
    check("answer-only: still answers the card", card2.get("status") == "answered"
          and (card2.get("answer") or {}).get("source") == "epic", (rc, text, card2))

    # Test --answer-only with --detach
    park(proj, 3)
    tickets.add(repo, 200, "Later epic", requires=[3], kind="epic")
    rc_rule, text_rule = epic_cli("rule", repo, 200, "Every wall is wood")
    check("answer-only+detach: fixture rule recorded", rc_rule == 0, (rc_rule, text_rule))
    script([match("q3")])
    LAUNCHED[:] = []
    rc_detach, text_detach = epic_cli("sweep", repo, 200, "--answer-only", "--detach")
    check("answer-only+detach: command succeeds", rc_detach == 0, (rc_detach, text_detach))
    check("answer-only+detach: only the sweep itself is detached, with --answer-only",
          LAUNCHED == [["epic", "sweep", repo, "200", "--answer-only"]], LAUNCHED)
    child = list(LAUNCHED[0]) if LAUNCHED else []
    LAUNCHED[:] = []
    rc_child, text_child = call(child)
    check("answer-only+detach: the detached sweep launches no drivers", rc_child == 0 and LAUNCHED == [],
          (rc_child, text_child, LAUNCHED))
    card3 = cards(repo, 3)[0]
    check("answer-only+detach: still answers the card", card3.get("status") == "answered"
          and (card3.get("answer") or {}).get("source") == "epic", (rc_child, text_child, card3))


def reuse_apply_is_opt_in():
    proj = make_repo("shed", 'questions:\n  epic_answers: "apply"\n',
                     outside_yaml='provider: "local"\ncheck:\n  full: "true"\nquestions:\n  epic_answers: "apply"\n')
    repo = repoconfig.repo_name(proj)
    script([])
    doctor(proj)
    park(proj, 1)
    park(proj, 2)
    park(proj, 3, kind="risk")
    tickets.add(repo, 100, "Epic", requires=[1, 2, 3], kind="epic")
    call(["answer", "1", "--repo", repo], stdin="q1: wood\n")
    script([match("q2"), match("q3")])
    LAUNCHED[:] = []
    rc, text = epic_cli("sweep", repo, 100)
    answer = cards(repo, 2)[0].get("answer") or {}
    check("apply: when opted in, the sweep answers the sibling's card",
          rc == 0 and answer.get("source") == "epic" and answer.get("ruling_id") == "R1", (rc, text, answer))
    check("apply: the finished batch is sent on by a detached driver",
          ["drive", repo, "2", "answered"] in LAUNCHED, LAUNCHED)
    check("apply: a risk question is never applied", rc == 0 and cards(repo, 3)[0].get("status") == "open",
          cards(repo, 3)[0])
    check("apply: ticket context still builds", context.build(FlowDir.find(repo, 2)).issue == 2)


# ---- sibling set ---------------------------------------------------------------------------------

class FakeProvider(Provider):
    name = "fake"

    def list_open(self, limit):
        return [OpenItem(number=n, title="Item %d" % n, kind="issue") for n in range(1, 10)]


def sibling_set():
    proj = make_repo("barn")
    repo = repoconfig.repo_name(proj)
    flows = {n: FlowDir.create(repo, n, "Item %d" % n, proj) for n in (1,)}
    tickets.add(repo, 5, "Item 5")
    tickets.add(repo, 3, "Item 3")
    tickets.add(repo, 1, "Item 1", requires=[3], related=[5])
    tickets.add(repo, 4, "Item 4", requires=[1])
    tickets.add(repo, 2, "Item 2")
    tickets.add(repo, 8, "Item 8")
    tickets.add(repo, 100, "Epic", requires=[1, 2], kind="epic")
    ctx = context.build(flows[1])
    ctx.provider = FakeProvider()
    got = siblings.build(ctx, [])["issues"]

    def relation(n):
        return (got.get(str(n)) or {}).get("relation")

    check("siblings: an epic sibling", relation(2) == "epic", got)
    check("siblings: a required ticket", relation(3) == "requires", got)
    check("siblings: a ticket that requires this one", relation(4) == "required_by", got)
    check("siblings: a related ticket", relation(5) == "related", got)
    check("siblings: an unlinked ticket outside the epic is not an epic sibling", relation(8) != "epic", got)
    dep = siblings.build(ctx, [7])["issues"]
    check("siblings: the depends_on parameter still works", "7" in dep, dep)


# ---- docs ----------------------------------------------------------------------------------------

def docs():
    using = (ROOT / "docs" / "tower" / "USING.md").read_text().lower()
    for term in ("merge-contended", "15 min", "answered but not resumed", "rule for epic", "group by epic",
                 "suggest", "related"):
        check("docs: USING.md covers %r" % term, term in using)


for _fn in (limit_after_15_minutes, merge_contended_after_2_minutes, twice_per_class, hand_resume_not_counted,
            other_classes_never_retried, pause_dry_failure_and_staleness, slots,
            answered_not_resumed, answered_guards, reuse_in_suggest_mode, sweep_respects_throttle,
            sweep_answer_only_flag, reuse_apply_is_opt_in, sibling_set, docs):
    scenario(_fn.__name__, _fn)

h.summarize_and_exit()
