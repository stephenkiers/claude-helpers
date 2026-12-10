#!/usr/bin/env python3
"""
The Flow v3 epic layer (docs/v3/EPIC.md): the rulings ledger, the matcher, the sweep, the board and the
supervisor's bounded heals. Stages are fakes defined here; the matcher's model call is the fake claude
binary. Nothing is launched for real: every detached launch is recorded instead.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="flow3-epic-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)
for name in ("FLOW3_FLEET_COOLOFF", "FLOW3_FLEET_GRACE", "FLOW3_STAGES"):
    os.environ.pop(name, None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, context, epic, fleet, questions, record, repoconfig  # noqa: E402
from scripts.flow3.repoconfig import ConfigError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowStop, StageResult  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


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
    cfg = clone / ".claude" / "flow.yaml"
    cfg.parent.mkdir(parents=True)
    cfg_text = 'provider: "local"\ncheck:\n  full: "true"\n' + extra_yaml
    cfg.write_text(cfg_text)
    if outside_yaml is not None:
        # Trust-widening values (epic_answers "apply") count only from the outside file.
        repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
        repoconfig.external_config_file(clone).write_text(outside_yaml)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    for n in range(1, 10):
        (issues / ("%d.md" % n)).write_text("# Wall %d\n\nBuild wall %d.\n" % (n, n))
    return clone


# What the fake plan stage does per issue: a question to ask, or the stop class to raise.
ASK = {}
STOP = {}


def question(issue, kind="architecture", themes=("building-materials",)):
    return {"id": "q%d" % issue, "kind": kind, "reversible": True, "themes": list(themes),
            "question": "What is wall %d built from?" % issue,
            "context": "While planning wall %d in src/wall.py the step needs the material." % issue,
            "risk": "the wall is rebuilt if this is wrong",
            "options": [{"id": "wood", "label": "Wood", "consequence": "A timber frame"},
                        {"id": "brick", "label": "Brick", "consequence": "A brick wall"}],
            "recommended": "wood"}


def _stage(stage):
    def run(ctx):
        issue = int(ctx.flow.get("issue"))
        if stage == "plan" and issue in STOP:
            raise FlowStop(STOP[issue], "fake %s stop for #%d" % (STOP[issue], issue))
        if stage == "plan" and issue in ASK:
            batch = questions.open_batch(ctx.flow)
            if batch is not None and batch.get("stage") == stage:
                questions.take_answers(ctx, stage)
            else:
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
            rc = cli.main(argv, stages=STAGES)
    finally:
        sys.stdin = old
    return rc, out.getvalue(), err.getvalue()


def script(calls, default=None):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    doc = {"calls": calls}
    if default is not None:
        doc["default"] = default
    SCRIPT.write_text(json.dumps(doc))


def matcher_calls():
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if r["role"] == "epic_matcher"]


def match(label, confidence, ruling="R1", option="wood", reason="same decision about the material"):
    return {"role": "epic_matcher", "label": label,
            "output": {"ruling_id": ruling, "option_id": option, "confidence": confidence, "reason": reason}}


LAUNCHED = []
_gone = subprocess.Popen(["true"])
_gone.wait()
DEAD_PID = _gone.pid  # a recorded launch must not look like a live driver


def record_launch(args, log):
    LAUNCHED.append(list(args))
    return DEAD_PID


fleet.launch_detached = record_launch


def status(repo, issue):
    flow = FlowDir.find(repo, issue)
    return flow.flow_state().status if flow else None


def open_cards(repo, issue):
    batch = questions.open_batch(FlowDir.find(repo, issue)) or {}
    return [c for c in batch.get("cards") or [] if c.get("status") == "open"]


h = Harness("Flow v3 epic layer")

APPLY_YAML = 'questions:\n  epic_answers: "apply"\n'
proj = make_repo("house", APPLY_YAML, outside_yaml='provider: "local"\ncheck:\n  full: "true"\n' + APPLY_YAML)
REPO = repoconfig.repo_name(proj)
rc, out, err = call(["doctor", "--repo-root", str(proj)])
h.test_result("doctor passes in the sandbox", rc == 0, out + err)

# ---- config ----------------------------------------------------------------------------------------------
cfg = repoconfig.load(make_repo("defaults"))
h.test_result("questions.epic_answers defaults to suggest", cfg.questions_epic_answers == "suggest",
              cfg.questions_epic_answers)
h.test_result("the rendered flow.yaml carries epic_answers", 'epic_answers: "suggest"' in repoconfig.render(
    {"check": {"full": "true"}}), "")
try:
    repoconfig.parse('check: {full: "true"}\nquestions: {epic_answers: "always"}\n')
    bad = False
except ConfigError as exc:
    bad = "epic_answers" in str(exc)
h.test_result("a bad questions.epic_answers is a config error", bad, "")
h.test_result("suggest and off parse", repoconfig.parse(
    'check: {full: "true"}\nquestions: {epic_answers: "suggest"}\n').questions_epic_answers == "suggest", "")

# ---- the fleet and its ledger ----------------------------------------------------------------------------
for n in (1, 2, 3, 4, 5):
    ASK[n] = question(n)
ASK[5] = question(5, kind="risk")
STOP[6] = "limit"
STOP[7] = "runner"
FID = fleet.start(REPO, proj, fleet.parse_specs("1,2,3,4,5,6,7"), 3, launch=record_launch)
doc = fleet.load_fleet(FID)
h.test_result("a ticket belongs to the fleet that lists it", (epic.fleet_of(REPO, 2) or {}).get("id") == FID
              and epic.fleet_of(REPO, 99) is None, "")
h.test_result("the default fleet is the unfinished one", (epic.default_fleet(REPO) or {}).get("id") == FID, "")
h.test_result("the epic sidecar does not show up as a fleet", [d["id"] for d in fleet.list_fleets(REPO)] == [FID]
              and epic.epic_dir(REPO, FID).is_dir(), "")
h.test_result("a new fleet has no rulings", epic.read_rulings(REPO, FID) == [], "")

# ---- no rulings: no matcher call, and the same question is asked in three tickets -------------------------
script([])
for n in (1, 2, 3):
    rc, out, err = call(["run", str(n), "--repo-root", str(proj), "--title", "Wall %d" % n])
h.test_result("three tickets park on the same question", [status(REPO, n) for n in (1, 2, 3)] == ["waiting_human"] * 3,
              str([status(REPO, n) for n in (1, 2, 3)]) + err)
h.test_result("with no rulings the matcher is never called", matcher_calls() == [], str(matcher_calls()))

data = epic.board(doc)
themes = data["themes"]
h.test_result("the board groups the three questions under one theme",
              len(themes) == 1 and themes[0]["theme"] == "building-materials" and len(themes[0]["items"]) == 3,
              str([(g["theme"], len(g["items"])) for g in themes]))
h.test_result("all three are new, so the board says changed", len(data["new"]) == 3 and epic.verdict(data) == "changed",
              str(data["new"]))
text = epic.render(data)
h.test_result("the rendered board names the theme, every ticket and the reply form",
              "Theme: building-materials (3 questions, #1, #2, #3)" in text and "reply --repo" in text
              and text.count("(new)") == 3 and "What is wall 2 built from?" in text, text)
epic.mark_shown(doc, data["keys"])
data = epic.board(doc)
h.test_result("once shown, nothing is new; tickets not yet started keep the fleet moving",
              data["new"] == [] and epic.verdict(data) == "" and data["moving"] == [4, 5, 6, 7], str(data["moving"]))

# ---- an answer becomes a ruling --------------------------------------------------------------------------
LAUNCHED[:] = []
rc, out, err = call(["answer", "1", "--repo", REPO], stdin="q1: wood\n")
rows = epic.read_rulings(REPO, FID)
h.test_result("answering a card writes ruling R1",
              rc == 0 and len(rows) == 1 and rows[0]["id"] == "R1" and rows[0]["answer"] == "wood"
              and rows[0]["issue"] == 1 and rows[0]["source"] == "answer" and rows[0]["kind"] == "architecture",
              out + err + str(rows))
h.test_result("the answer sends the ticket on and wakes the fleet's supervisor",
              ["drive", REPO, "1", "answered"] in LAUNCHED and ["fleet", "supervise", FID] in LAUNCHED, str(LAUNCHED))
h.test_result("the other parked tickets are now unchecked", epic.unchecked(doc) == [2, 3], str(epic.unchecked(doc)))
data = epic.board(doc)
h.test_result("while the sweep is due, the board keeps waiting rather than saying blocked",
              epic.verdict(data) == "" and data["settling"] == [2, 3], str(data["moving"]))
what, _ = epic.wait(FID, timeout=0, sleep=lambda s: None)
h.test_result("board --wait times out as unchanged", what == "unchanged", what)

# ---- the sweep -------------------------------------------------------------------------------------------
script([match("q2", "high"), match("q3", "low")])
LAUNCHED[:] = []
lines = epic.sweep(doc, context.build, record_launch)
h.test_result("the sweep answers the ticket the ruling decides and sends it on",
              open_cards(REPO, 2) == [] and ["drive", REPO, "2", "answered"] in LAUNCHED
              and any("#2 q2 answered" in ln for ln in lines), str(lines) + str(LAUNCHED))
dec = [d for d in record.read_decisions(FlowDir.find(REPO, 2)) if d.get("question_id") == "q2"]
ans = (dec[0].get("answer") or {}) if dec else {}
h.test_result("the reused answer is recorded with source epic and its ruling",
              ans.get("source") == "epic" and ans.get("ruling_id") == "R1" and ans.get("option_id") == "wood"
              and "#1" in str(ans.get("reason")), str(ans))
c3 = open_cards(REPO, 3)
h.test_result("a low-confidence match leaves the card open with the earlier answer on it",
              len(c3) == 1 and (c3[0].get("earlier") or {}).get("ruling_id") == "R1"
              and c3[0].get("epic_checked") == 1 and ["drive", REPO, "3", "answered"] not in LAUNCHED, str(c3))
h.test_result("the sweep made one matcher call per open card", len(matcher_calls()) == 2, str(len(matcher_calls())))
again = epic.sweep(doc, context.build, record_launch)
h.test_result("a second sweep at the same ledger version calls nothing",
              again == [] and len(matcher_calls()) == 2 and epic.unchecked(doc) == [], str(again))
data = epic.board(doc)
text = epic.render(data)
h.test_result("the board lists what was answered for the human, with the overrule command",
              len(data["reused"]) == 1 and "ANSWERED FROM YOUR EARLIER ANSWERS (1)" in text
              and "overrule 2 q2 <wood|brick>" in text and "RULINGS IN FORCE (1)" in text, text)
h.test_result("the open card shows the earlier answer", "You answered something like this earlier in this fleet" in text
              and "Nothing is applied until you answer." in text, text)

rc, out, err = call(["drive", REPO, "2", "answered"])
h.test_result("the swept ticket continues past its question", status(REPO, 2) not in ("waiting_human", "stopped"),
              "%s %s" % (status(REPO, 2), out + err))
h.test_result("the swept ticket reaches the merge gate", status(REPO, 2) == "merge_gate", status(REPO, 2))
rc, out, err = call(["gate", "2", "--repo", REPO])
h.test_result("the merge gate lists the answer taken from the earlier one", "ruling R1" in out, out + err)

# ---- the resolver hook: a later ticket never shows the card ----------------------------------------------
script([match("q4", "high"), match("q5", "high")])
rc, out, err = call(["run", "4", "--repo-root", str(proj), "--title", "Wall 4"])
h.test_result("a ticket that plans after the ruling is not parked for it",
              status(REPO, 4) not in ("waiting_human", "stopped") and len(matcher_calls()) == 1,
              "%s %s" % (status(REPO, 4), out + err))
dec4 = [d for d in record.read_decisions(FlowDir.find(REPO, 4)) if d.get("question_id") == "q4"]
h.test_result("the later ticket's question was answered from the ruling",
              len(dec4) == 1 and dec4[0]["answer"]["source"] == "epic" and dec4[0]["answer"]["ruling_id"] == "R1",
              str(dec4))
rc, out, err = call(["run", "5", "--repo-root", str(proj), "--title", "Wall 5"])
c5 = open_cards(REPO, 5)
h.test_result("a risk question is never answered from a ruling, only annotated",
              status(REPO, 5) == "waiting_human" and len(c5) == 1
              and (c5[0].get("earlier") or {}).get("confidence") == "high", "%s %s" % (status(REPO, 5), c5))

# ---- judge: modes and failures ---------------------------------------------------------------------------
ctx3 = context.build(FlowDir.find(REPO, 3))
active = epic.active_rulings(epic.read_rulings(REPO, FID))
view = {"id": "j1", "kind": "architecture", "question": "Material?", "context": "",
        "options": [{"id": "wood", "label": "Wood", "consequence": ""}]}
script([match("j1", "high")])
a, note = epic.judge(ctx3, active, view, "suggest")
h.test_result("suggest mode never applies, even at high confidence",
              a is None and note is not None and note["option_id"] == "wood", str(note))
script([match("j1", "high")])
a, note = epic.judge(ctx3, active, view, "off")
h.test_result("off mode makes no call", a is None and note is None and matcher_calls() == [], "")
script([match("j1", "high", option="stone")])
a, note = epic.judge(ctx3, active, view, "apply")
h.test_result("an option the question does not offer is never applied", a is None and note is not None
              and note["option_id"] == "", str(note))
script([match("j1", "high", ruling="R99")])
a, note = epic.judge(ctx3, active, view, "apply")
h.test_result("an unknown ruling id is ignored", a is None and note is None, str(note))
script([{"role": "epic_matcher", "label": "j1", "output": {"confidence": "none"}}])
a, note = epic.judge(ctx3, active, view, "apply")
h.test_result("no match leaves the question alone", a is None and note is None, str(note))
h.test_result("no rulings, no call", epic.judge(ctx3, [], view, "apply") == (None, None), "")

# ---- stated rules, supersede and overrule ----------------------------------------------------------------
rc, out, err = call(["fleet", "rule", FID, "Every", "wall", "is", "wood"])
rows = epic.read_rulings(REPO, FID)
h.test_result("fleet rule records a stated rule", rc == 0 and rows[-1]["source"] == "stated"
              and rows[-1]["answer_text"] == "Every wall is wood" and rows[-1]["id"] == "R2", out + err)
rc, out, err = call(["fleet", "rule", FID], stdin="   \n")
h.test_result("an empty rule is refused", rc == 1, out + err)
h.test_result("a new rule makes the open cards unchecked again", epic.unchecked(doc) == [3, 5], str(epic.unchecked(doc)))
rid = epic.note_overrule(FlowDir.find(REPO, 1), "q1", "brick", "the site is damp")
active = epic.active_rulings(epic.read_rulings(REPO, FID))
h.test_result("overruling your own answer replaces its ruling",
              rid == "R3" and [r["id"] for r in active] == ["R2", "R3"] and active[-1]["answer"] == "brick"
              and active[-1]["answer_text"] == "Brick", str(active))
h.test_result("overruling an answer the matcher applied leaves the ledger alone",
              epic.note_overrule(FlowDir.find(REPO, 2), "q2", "brick", "x") is None
              and len(epic.read_rulings(REPO, FID)) == 3, "")
rc, out, err = call(["fleet", "rulings", FID])
h.test_result("fleet rulings prints what is in force", rc == 0 and "2 ruling(s) in force" in out
              and "stated rule: Every wall is wood" in out and "Brick" in out and "R1" not in out, out + err)
h.test_result("reusers names the tickets answered from the superseded ruling",
              [(r["issue"], r["question_id"]) for r in epic.reusers(doc, "R1")] == [(2, "q2"), (4, "q4")]
              and epic.reusers(doc, "R3") == [], str(epic.reusers(doc, "R1")))
_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    cli._warn_superseded_reuse(FlowDir.find(REPO, 1), "R3")
h.test_result("an overrule warns about answers taken from the superseded ruling and changes none",
              "#2 [q2]" in _buf.getvalue() and "#4 [q4]" in _buf.getvalue() and "superseded ruling R1" in _buf.getvalue()
              and "overrule 2 q2 <wood|brick>" in _buf.getvalue()
              and any(d.get("answer", {}).get("source") == "epic" for d in record.read_decisions(FlowDir.find(REPO, 2))),
              _buf.getvalue())
_text = epic.render(epic.board(doc))
h.test_result("the board marks an answer based on a superseded ruling",
              "based on a superseded ruling" in _text, _text)
rc, out, err = call(["answer", "3", "--repo", REPO], stdin="q3: brick\n")
rows = epic.read_rulings(REPO, FID)
h.test_result("each answer adds one ruling", rc == 0 and rows[-1]["id"] == "R4" and rows[-1]["issue"] == 3, out + err)

# ---- the supervisor's bounded heals ----------------------------------------------------------------------
call(["run", "6", "--repo-root", str(proj), "--title", "Wall 6"])
call(["run", "7", "--repo-root", str(proj), "--title", "Wall 7"])
doc = fleet.load_fleet(FID)
h.test_result("both tickets stopped", status(REPO, 6) == "stopped" and status(REPO, 7) == "stopped",
              "%s %s" % (status(REPO, 6), status(REPO, 7)))
h.test_result("a limit stop will be healed, a runner stop will not",
              fleet.will_heal(doc, 6, "limit") and not fleet.will_heal(doc, 7, "runner") and fleet.heal_pending(doc), "")
data = epic.board(doc)
stops = {s["issue"]: s for s in data["stops"]}
h.test_result("a stop the fleet will retry is not put to the human; the other is",
              stops[6]["healing"] and stops[6]["key"] not in data["keys"] and not stops[7]["healing"]
              and stops[7]["key"] in data["keys"] and 6 in data["moving"], str(stops))
LAUNCHED[:] = []
launched = {}
os.environ["FLOW3_FLEET_COOLOFF"] = "9999"
n_wait = fleet._auto_resume(doc, 3, launched, record_launch)
os.environ["FLOW3_FLEET_COOLOFF"] = "0"
n_go = fleet._auto_resume(doc, 3, launched, record_launch)
n_again = fleet._auto_resume(doc, 3, launched, record_launch)
h.test_result("the stop is resumed once, after the cool-off, and never again",
              (n_wait, n_go, n_again) == (0, 1, 0) and LAUNCHED == [["resume", REPO, "6"]]
              and not fleet.will_heal(fleet.load_fleet(FID), 6, "limit"), "%s %s" % ((n_wait, n_go, n_again), LAUNCHED))
os.environ["FLOW3_FLEET_COOLOFF"] = "0"
doc = fleet.load_fleet(FID)
h.test_result("no room under the cap, no resume", fleet._auto_resume(doc, 0, {}, record_launch) == 0, "")
h.test_result("after its one retry the stop is the human's", not fleet.heal_pending(doc)
              and {s["issue"]: s for s in epic.board(doc)["stops"]}[6]["key"] in epic.board(doc)["keys"], "")

# Ticket 1 and ticket 3 are fully answered and no driver picked them up (the launches were recorded, not run).
stalled = [int(f.get("issue")) for f in epic.stalled_answered(doc, 0)]
h.test_result("a fully answered parked ticket with no driver is found", stalled == [1, 3], str(stalled))
h.test_result("inside the grace period it is left alone", epic.stalled_answered(doc, 9999) == [], "")
os.environ["FLOW3_FLEET_GRACE"] = "0"
LAUNCHED[:] = []
for _ in range(4):
    fleet._send_on_answered(doc, record_launch)
h.test_result("it is sent on at most twice per batch",
              LAUNCHED.count(["drive", REPO, "1", "answered"]) == 2 and LAUNCHED.count(["drive", REPO, "3", "answered"]) == 2,
              str(LAUNCHED))

# ---- the supervisor's pulse ------------------------------------------------------------------------------
LAUNCHED[:] = []
h.test_result("a dead supervisor with work left is restarted",
              epic.ensure_supervisor(doc) and LAUNCHED == [["fleet", "supervise", FID]], str(LAUNCHED))
LAUNCHED[:] = []
with nonblocking_flock(fleet.fleets_dir(REPO) / ("%s.lock" % FID)):
    alive = epic.supervisor_alive(doc)
    started = epic.ensure_supervisor(doc, force=True)
h.test_result("a live supervisor is never doubled", alive and not started and LAUNCHED == [], str(LAUNCHED))
epic.ensure_supervisor(doc, force=True)
h.test_result("a human resume starts it with --kick", LAUNCHED == [["fleet", "supervise", FID, "--kick"]], str(LAUNCHED))
LAUNCHED[:] = []
epic.kick(REPO, 99)
h.test_result("a ticket in no fleet kicks nothing", LAUNCHED == [], str(LAUNCHED))

# ---- one supervisor pass, end to end ---------------------------------------------------------------------
# Ticket 5 still has its risk card open and unchecked against R2..R4. One pass sweeps it (a note only).
script([], default={"output": {"ruling_id": "R4", "option_id": "brick", "confidence": "high", "reason": "same"}})


class Stop(Exception):
    pass


def one_pass(secs):
    raise Stop()


LAUNCHED[:] = []
try:
    fleet.supervise(FID, launch=record_launch, sleep=one_pass)
except Stop:
    pass
c5 = open_cards(REPO, 5)
h.test_result("a supervisor pass sweeps the open cards and still answers no risk question",
              len(c5) == 1 and c5[0].get("epic_checked") == 4 and (c5[0].get("earlier") or {}).get("ruling_id") == "R4",
              str(c5))

# ---- blocked on the human --------------------------------------------------------------------------------
for n in (1, 3):
    call(["drive", REPO, str(n), "answered"])
doc = fleet.load_fleet(FID)
data = epic.board(doc)
epic.mark_shown(doc, data["keys"])
data = epic.board(doc)
h.test_result("with every ticket parked, gated or stopped and nothing new, the fleet is blocked on the human",
              epic.verdict(data) == "blocked-on-you", "%s %s %s" % (data["moving"], data["new"], data["tickets"]))
what, _ = epic.wait(FID, timeout=0, sleep=lambda s: None)
h.test_result("board --wait returns blocked-on-you at once", what == "blocked-on-you", what)

# ---- the cli ---------------------------------------------------------------------------------------------
rc, out, err = call(["fleet", "board", FID])
h.test_result("fleet board prints the board", rc == 0 and out.startswith("EPIC BOARD  fleet %s" % FID)
              and "TICKETS" in out and "STOPS (2)" in out, out + err)
rc, out, err = call(["fleet", "board", "--repo", REPO])
h.test_result("fleet board finds the fleet by itself, and nothing is new the second time",
              rc == 0 and FID in out and "(new)" not in out, out + err)
rc, out, err = call(["fleet", "board", "--repo-root", str(proj)])
h.test_result("fleet board finds the fleet from a checkout path", rc == 0 and FID in out, out[:200] + err)
rc, out, err = call(["fleet", "board", FID, "--wait", "--timeout", "0"])
h.test_result("board --wait leads with a verdict line", rc == 0 and out.splitlines()[0] in (
    "BOARD blocked-on-you", "BOARD unchanged", "BOARD changed"), out[:200] + err)
rc, out, err = call(["fleet", "board", FID, "--json"])
h.test_result("board --json is the plain data", rc == 0 and json.loads(out)["fleet"] == FID, out[:200] + err)
rc, out, err = call(["fleet", "board", "nope"])
h.test_result("an unknown fleet is exit 1", rc == 1, err)
LAUNCHED[:] = []
rc, out, err = call(["fleet", "start", "8>9", "--repo-root", str(proj), "--rule", "Nails, not screws"])
new = [d for d in fleet.list_fleets(REPO) if d["id"] != FID]
rows = epic.read_rulings(REPO, new[0]["id"]) if new else []
h.test_result("fleet start --rule records the rule before anything plans",
              rc == 0 and len(rows) == 1 and rows[0]["answer_text"] == "Nails, not screws"
              and "1 rule(s) recorded" in out, out + err)

# ---- round 2: ledger ids, concurrent appenders, sweep failures, unreadable tickets, rule text, fault lines ----
import threading  # noqa: E402


def _fresh_epic(name, spec, outside=True):
    # outside=False: the committed flow.yaml alone, for tests that never run a sweep or a trust-widening value.
    proj_n = make_repo(name, APPLY_YAML, outside_yaml=('provider: "local"\ncheck:\n  full: "true"\n' + APPLY_YAML)
                       if outside else None)
    repo_n = repoconfig.repo_name(proj_n)
    call(["doctor", "--repo-root", str(proj_n)])
    fid_n = fleet.start(repo_n, proj_n, fleet.parse_specs(spec), 3, launch=record_launch)
    return proj_n, repo_n, fid_n


def _parked_pair(name):
    # Tickets 1 and 2 park with open cards; ticket 3 is answered, so the ledger holds one ruling (R1).
    proj_n, repo_n, fid_n = _fresh_epic(name, "1,2,3")
    script([])
    for n in (1, 2, 3):
        call(["run", str(n), "--repo-root", str(proj_n), "--title", "Wall %d" % n])
    call(["answer", "3", "--repo", repo_n], stdin="q3: wood\n")
    return repo_n, fid_n, fleet.load_fleet(fid_n)


# D14: ledger ids survive a corrupt line and the version is the largest suffix.
proj_i, repo_i, fid_i = _fresh_epic("ledger-ids", "1", outside=False)
ledger_i = Path(epic.epic_dir(repo_i, fid_i)) / "rulings.jsonl"
ledger_i.parent.mkdir(parents=True, exist_ok=True)
ledger_i.write_text(json.dumps({"id": "R1", "source": "stated", "answer_text": "one"}) + "\n"
                    + "{not json\n"
                    + json.dumps({"id": "R5", "source": "stated", "answer_text": "five"}) + "\n")
skipped_i = io.StringIO()
with contextlib.redirect_stderr(skipped_i):
    rows_i = epic.read_rulings(repo_i, fid_i)
h.test_result("a corrupt ledger line is skipped and the good rows are kept",
              [r.get("id") for r in rows_i] == ["R1", "R5"], str(rows_i))
h.test_result("the skipped ledger line is named on stderr by its line number",
              "skipped unreadable line 2" in skipped_i.getvalue() and "rulings.jsonl" in skipped_i.getvalue(),
              skipped_i.getvalue())
h.test_result("the ledger version is the largest id suffix", epic.ledger_version(rows_i) == 5,
              str(epic.ledger_version(rows_i)))
with contextlib.redirect_stderr(io.StringIO()):
    new_i = epic.add_ruling(repo_i, fid_i, {"source": "stated", "answer_text": "six"})
    ids_i = [r.get("id") for r in epic.read_rulings(repo_i, fid_i)]
h.test_result("the next id is one past the largest suffix and duplicates no existing id",
              new_i == "R6" and len(ids_i) == len(set(ids_i)) and ids_i.count("R6") == 1, str(ids_i))

# D14: concurrent appenders get distinct ids and every row is kept.
proj_c, repo_c, fid_c = _fresh_epic("ledger-threads", "1", outside=False)
made_c = []
errors_c = []
made_lock = threading.Lock()


def _append_one(i):
    try:
        rid = epic.add_ruling(repo_c, fid_c, {"source": "stated", "answer_text": "rule %d" % i})
        with made_lock:
            made_c.append(rid)
    except Exception as exc:  # recorded and asserted below
        with made_lock:
            errors_c.append(repr(exc))


threads_c = [threading.Thread(target=_append_one, args=(i,)) for i in range(8)]
with contextlib.redirect_stderr(io.StringIO()):
    for t in threads_c:
        t.start()
    for t in threads_c:
        t.join()
    rows_c = epic.read_rulings(repo_c, fid_c)
h.test_result("concurrent appenders all get distinct ids",
              not errors_c and len(made_c) == 8 and len(set(made_c)) == 8, str(errors_c) + str(made_c))
h.test_result("every concurrent append is in the ledger",
              len(rows_c) == 8 and sorted(r.get("id") for r in rows_c) == sorted(made_c), str(rows_c))

# D27: one ticket's failure does not stop the sweep, and it is not retried at the same ledger version.
repo_s, fid_s, doc_s = _parked_pair("sweep-fail")
built_s = []


def build_fail_first(flow):
    ctx = context.build(flow)
    issue = int(ctx.flow.get("issue"))
    built_s.append(issue)
    if issue == 1:
        raise RuntimeError("boom for ticket one")
    return ctx


script([match("q2", "high")])
LAUNCHED[:] = []
lines_s = epic.sweep(doc_s, build_fail_first, record_launch)
h.test_result("a failing ticket is logged as sweep failed and the other ticket is still swept",
              any("#1 sweep failed: RuntimeError: boom for ticket one" in ln for ln in lines_s)
              and open_cards(repo_s, 2) == [] and ["drive", repo_s, "2", "answered"] in LAUNCHED,
              str(lines_s) + str(LAUNCHED))
built_before_s = len(built_s)
matchers_before_s = len(matcher_calls())
epic.sweep(doc_s, build_fail_first, record_launch)
h.test_result("the failed ticket is not checked again at the same ledger version",
              built_s[built_before_s:].count(1) == 0 and len(matcher_calls()) == matchers_before_s, str(built_s))

# D27: a failing mark does not make the sweep raise.
repo_m, fid_m, doc_m = _parked_pair("mark-fail")


def build_fail_one(flow):
    ctx = context.build(flow)
    if int(ctx.flow.get("issue")) == 1:
        raise RuntimeError("boom for ticket one")
    return ctx


def mark_broken(*args, **kwargs):
    raise OSError("disk full")


real_mark = getattr(questions, "mark_epic_checked", None)
script([match("q2", "high")])
raised_m = None
lines_m = []
try:
    questions.mark_epic_checked = mark_broken
    lines_m = epic.sweep(doc_m, build_fail_one, record_launch)
except Exception as exc:
    raised_m = exc
finally:
    if real_mark is not None:
        questions.mark_epic_checked = real_mark
h.test_result("a failed mark does not make the sweep raise, and the sweep failed line is still returned",
              real_mark is not None and raised_m is None and any("#1 sweep failed" in ln for ln in lines_m),
              "%r %s" % (raised_m, lines_m))

# D20: max_calls caps the matcher calls in one sweep and leaves the rest unchecked.
repo_x, fid_x, doc_x = _parked_pair("max-calls")
script([match("q1", "low"), match("q2", "low")])
before_x = len(matcher_calls())
epic.sweep(doc_x, context.build, record_launch, max_calls=1)
h.test_result("max_calls caps the matcher calls in one sweep and leaves the rest unchecked",
              len(matcher_calls()) - before_x == 1 and len(epic.unchecked(fleet.load_fleet(fid_x))) == 1,
              str(len(matcher_calls()) - before_x))

# D29: one unreadable ticket does not hide the others from the board.
proj_u, repo_u, fid_u = _fresh_epic("unreadable", "1,2")
for n in (1, 2):
    call(["run", str(n), "--repo-root", str(proj_u), "--title", "Wall %d" % n])
doc_u = fleet.load_fleet(fid_u)
real_find_u = FlowDir.find
orig_dict_find_u = vars(FlowDir)["find"]


def find_broken_two(*args, **kwargs):
    if len(args) >= 2 and str(args[1]) == "2":
        raise ValueError("flow state unreadable")
    return real_find_u(*args, **kwargs)


data_u = None
err_u = None
FlowDir.find = find_broken_two
try:
    data_u = epic.board(doc_u)
except Exception as exc:
    err_u = repr(exc)
finally:
    setattr(FlowDir, "find", orig_dict_find_u)
rows_u = (data_u or {}).get("tickets") or []
if isinstance(rows_u, dict):
    rows_u = list(rows_u.values())
by_u = {int(r.get("issue")): r for r in rows_u if isinstance(r, dict) and r.get("issue") is not None}
h.test_result("a ticket whose flow cannot be read does not stop the board listing every ticket",
              err_u is None and sorted(by_u) == [1, 2], "%s %s" % (err_u, sorted(by_u)))
h.test_result("the unreadable ticket is marked unreadable with the error in its note",
              by_u.get(2, {}).get("status") == "unreadable" and "flow state unreadable" in str(by_u.get(2, {}).get("note")),
              str(by_u.get(2)))
render_err_u = None
try:
    epic.render(data_u or {})
except Exception as exc:
    render_err_u = repr(exc)
h.test_result("rendering a board with an unreadable ticket does not raise", render_err_u is None, str(render_err_u))
text_u = epic.render(data_u) if data_u else ""
row_u = next((ln for ln in text_u.splitlines() if "flow state unreadable" in ln), "")
h.test_result("the rendered board shows the unreadable ticket's row with its error, and the readable ticket",
              "#2" in row_u and any("#1" in ln and "Wall 1" in ln for ln in text_u.splitlines()), text_u)

# r0-2 / r0-9: wrong-typed state.json documents are isolated on the board, and their rows have #749's shape.
proj_w, repo_w, fid_w = _fresh_epic("wrong-shape", "1,2,3")
for n in (1, 2, 3):
    call(["run", str(n), "--repo-root", str(proj_w), "--title", "Wall %d" % n])


def _patch_state(number, **changes):
    path_w = FlowDir.find(repo_w, number).path / "state.json"
    doc_w = json.loads(path_w.read_text())
    doc_w.update(changes)
    path_w.write_text(json.dumps(doc_w))


_patch_state(2, flow=None)  # valid JSON, wrong type: TypeError in flow_state_of
_patch_state(3, issue=[1, 2])  # valid JSON, wrong type: TypeError in build_row
data_w = None
err_w = None
try:
    data_w = epic.board(fleet.load_fleet(fid_w))
except Exception as exc:
    err_w = repr(exc)
rows_w = {int(r["issue"]): r for r in (data_w or {}).get("tickets") or [] if isinstance(r, dict)}
h.test_result("wrong-typed state.json files do not stop the board listing every ticket",
              err_w is None and sorted(rows_w) == [1, 2, 3], "%s %s" % (err_w, sorted(rows_w)))
h.test_result("the healthy ticket beside wrong-typed ones still shows its title",
              rows_w.get(1, {}).get("status") != "unreadable" and rows_w.get(1, {}).get("title") == "Wall 1",
              str(rows_w.get(1)))
for n_w in (2, 3):
    row_w = rows_w.get(n_w, {})
    h.test_result("ticket #%d is an unreadable row with name, repo and error" % n_w,
                  row_w.get("status") == "unreadable" and row_w.get("repo") == repo_w
                  and str(row_w.get("name", "")).startswith("%d-" % n_w) and row_w.get("error")
                  and "\n" not in row_w["error"], str(row_w))
render_err_w = None
try:
    text_w = epic.render(data_w or {})
except Exception as exc:
    render_err_w = repr(exc)
h.test_result("rendering a board with wrong-typed flows does not raise", render_err_w is None, str(render_err_w))

# r0-2 / r0-9 / r0-30 / r0-35: with a ruling on file the matcher's check (unchecked) also runs over every flow.
# Wrong-typed flows (flow null, flow as a string, issue as a list, review_round null) must not take the board down.
proj_k, repo_k, fid_k = _fresh_epic("wrong-shape-rulings", "1,2,3,4,5")
for n in (1, 2, 3, 4, 5):
    call(["run", str(n), "--repo-root", str(proj_k), "--title", "Wall %d" % n])


def _patch_flow(repo, number, **changes):
    path_k = FlowDir.find(repo, number).path / "state.json"
    doc_k = json.loads(path_k.read_text())
    doc_k.update(changes)
    path_k.write_text(json.dumps(doc_k))


_patch_flow(repo_k, 2, flow=None)
_patch_flow(repo_k, 3, issue=[1, 2])
_path_k4 = FlowDir.find(repo_k, 4).path / "state.json"  # review_round lives in the "flow" block, not at the top
_doc_k4 = json.loads(_path_k4.read_text())
_doc_k4["flow"]["review_round"] = None
_path_k4.write_text(json.dumps(_doc_k4))
_patch_flow(repo_k, 5, flow="running")
with contextlib.redirect_stderr(io.StringIO()):
    epic.add_ruling(repo_k, fid_k, {"source": "stated", "answer_text": "walls are brick"})
data_k = None
err_k = None
try:
    data_k = epic.board(fleet.load_fleet(fid_k))
except Exception as exc:
    err_k = repr(exc)
rows_k = {int(r["issue"]): r for r in (data_k or {}).get("tickets") or [] if isinstance(r, dict)}
h.test_result("with rulings on file, wrong-typed flows do not stop the board listing every ticket",
              err_k is None and sorted(rows_k) == [1, 2, 3, 4, 5], "%s %s" % (err_k, sorted(rows_k)))
h.test_result("with rulings on file, the healthy ticket beside them still shows its title",
              rows_k.get(1, {}).get("status") != "unreadable" and rows_k.get(1, {}).get("title") == "Wall 1",
              str(rows_k.get(1)))
for n_k in (2, 3, 4, 5):
    row_k = rows_k.get(n_k, {})
    h.test_result("with rulings on file, ticket #%d is an unreadable row with name, repo and error" % n_k,
                  row_k.get("status") == "unreadable" and row_k.get("repo") == repo_k
                  and str(row_k.get("name", "")).startswith("%d-" % n_k) and row_k.get("error")
                  and "\n" not in row_k["error"], str(row_k))

# D28: rule text is stripped; blank text is refused, and fleet start refuses it before writing anything.
h.test_result("a stated rule is stripped of surrounding space", epic.check_rule_text("  brick  ") == "brick", "")
try:
    epic.check_rule_text("   ")
    blank_refused = False
except fleet.FleetError:
    blank_refused = True
h.test_result("blank rule text raises FleetError", blank_refused, "")
fleets_before_r = len(fleet.list_fleets(REPO))
launched_before_r = len(LAUNCHED)
rc_r, out_r, err_r = call(["fleet", "start", "9", "--repo-root", str(proj), "--rule", "   "])
h.test_result("fleet start refuses a blank rule before it writes or launches anything",
              rc_r == 1 and len(fleet.list_fleets(REPO)) == fleets_before_r and len(LAUNCHED) == launched_before_r,
              out_r + err_r)

# D8: a fleet whose every ticket is done is no longer the issue's fleet.
proj_f, repo_f, fid_f = _fresh_epic("finished", "8")
call(["run", "8", "--repo-root", str(proj_f), "--title", "Wall 8"])
before_f = epic.fleet_of(repo_f, 8)
h.test_result("a fleet with a ticket still open is the issue's fleet",
              (before_f or {}).get("id") == fid_f, str(before_f))
call(["merge", "8", "--repo", repo_f, "--merge", "--wait"])
h.test_result("the merged ticket is done", status(repo_f, 8) == "done", str(status(repo_f, 8)))
h.test_result("a fleet whose only ticket is done is not returned by fleet_of", epic.fleet_of(repo_f, 8) is None,
              str(epic.fleet_of(repo_f, 8)))

# D18/D19: fault lines sit directly under the title.
fault_data = dict(epic.board(fleet.load_fleet(FID)))
fault_data["supervisor_dying"] = True
fault_data["epic_error"] = {"message": "boom", "count": 3}
fault_lines = epic.render(fault_data).splitlines()
h.test_result("a dying supervisor and a failing epic layer are named as the second and third lines",
              len(fault_lines) >= 3 and fault_lines[1] == "Supervisor keeps dying; see %s.log" % FID
              and fault_lines[2] == "Epic layer failing: boom (x3)", "\n".join(fault_lines[:4]))
healthy_data = dict(epic.board(fleet.load_fleet(FID)))
healthy_data["supervisor_dying"] = False
healthy_data["epic_error"] = None
healthy_text = epic.render(healthy_data)
h.test_result("a healthy board carries no fault lines",
              "Supervisor keeps dying" not in healthy_text and "Epic layer failing" not in healthy_text, "")

# Round 3 follow-up: a torn ledger line, an overrule keyed to its batch, and each module importable first.
from scripts.flow3 import epic_rulings as er  # noqa: E402
proj_t, repo_t, fid_t = _fresh_epic("torn-line", "1", outside=False)
with contextlib.redirect_stderr(io.StringIO()):
    epic.add_ruling(repo_t, fid_t, {"source": "stated", "answer_text": "before the tear"})
with open(str(er._rulings_path(repo_t, fid_t)), "a") as torn_fh:
    torn_fh.write('{"id": "R2", "source": "answer", "answer_text": "half a row')  # no newline: a crash mid-write
with contextlib.redirect_stderr(io.StringIO()):
    epic.add_ruling(repo_t, fid_t, {"source": "stated", "answer_text": "after the tear"})
texts_t = [r.get("answer_text") for r in epic.read_rulings(repo_t, fid_t)]
h.test_result("a row appended after a torn last line is not swallowed by it",
              "after the tear" in texts_t and "before the tear" in texts_t, str(texts_t))

class _FakeFlow:
    name = "fake-1"

    def get(self, key, default=None):
        return {"repo": repo_t, "issue": 1}.get(key, default)

# Batch plan:A answered q1 (R-row); batch plan:B's q1 was applied by the matcher. Overruling plan:B's q1 must not
# supersede plan:A's row.
with contextlib.redirect_stderr(io.StringIO()):
    rid_a = epic.add_ruling(repo_t, fid_t, {"source": "answer", "flow": "fake-1", "issue": 1, "question_id": "q1",
                                             "kind": "architecture", "options": [{"id": "wood", "label": "Wood"},
                                                                                  {"id": "brick", "label": "Brick"}],
                                             "answer": "wood", "answer_text": "Wood", "batch": "plan:A",
                                             "supersedes": "", "question": "wall 1?", "themes": [], "reason": ""})
    epic.note_overrule(_FakeFlow(), "q1", "brick", "changed my mind", "plan:B")
active_t = [r.get("id") for r in epic.active_rulings(epic.read_rulings(repo_t, fid_t))]
h.test_result("an overrule keyed to another batch leaves that batch's ruling in force",
              rid_a in active_t, str(active_t))

# Each epic-layer module imports cleanly when it is the first thing a fresh interpreter loads (D9).
for mod_t in ("epic_rulings", "epic_matcher", "epic_board", "epic", "fleet"):
    proc_t = subprocess.run([sys.executable, "-c", "import scripts.flow3.%s" % mod_t], cwd=str(ROOT),
                            capture_output=True, text=True)
    h.test_result("scripts.flow3.%s imports first in a fresh interpreter" % mod_t, proc_t.returncode == 0,
                  proc_t.stderr.strip()[-200:])

# ---- decisions from the review: overrule, matcher retries, restart cap, prompt window, free text --------------
from scripts.flow3 import epic_matcher as em  # noqa: E402


def _answered_row(flow_name, issue, qid, batch, answer="wood", text="Wood", options=True):
    return {"source": "answer", "flow": flow_name, "issue": issue, "question_id": qid, "kind": "architecture",
            "options": [{"id": "wood", "label": "Wood"}, {"id": "brick", "label": "Brick"}] if options else [],
            "answer": answer, "answer_text": text, "batch": batch, "supersedes": "", "question": "wall?",
            "themes": [], "reason": ""}


def _active_ids(repo, fid):
    return [r.get("id") for r in epic.active_rulings(epic.read_rulings(repo, fid))]


# 1A: an overrule replaces only the ruling of the answer being overruled.
repo_o, fid_o, doc_o = _parked_pair("overrule-source")
flow_o1, flow_o2 = FlowDir.find(repo_o, 1), FlowDir.find(repo_o, 2)
with contextlib.redirect_stderr(io.StringIO()):
    old_o1 = epic.add_ruling(repo_o, fid_o, _answered_row(flow_o1.name, 1, "q1", "plan:earlier"))
    old_o2 = epic.add_ruling(repo_o, fid_o, _answered_row(flow_o2.name, 2, "q2", "plan:earlier"))
script([match("q1", "high"), match("q2", "low")])
epic.sweep(fleet.load_fleet(fid_o), context.build, record_launch)
dec_o1 = next((d for d in record.read_decisions(flow_o1) if d.get("question_id") == "q1"), {})
h.test_result("the matcher answered q1 on ticket 1, and the decision says so",
              (dec_o1.get("answer") or {}).get("source") == "epic" and cli._overruled_answer(flow_o1, "q1")[0] is False,
              str(dec_o1))
count_o = len(epic.read_rulings(repo_o, fid_o))
rc_o, out_o, err_o = call(["overrule", "1", "q1", "brick", "--repo", repo_o, "--reason", "damp site"])
h.test_result("overruling an answer the fleet applied leaves the ticket's earlier ruling in force and adds none",
              rc_o == 0 and old_o1 in _active_ids(repo_o, fid_o) and len(epic.read_rulings(repo_o, fid_o)) == count_o,
              out_o + err_o)
call(["answer", "2", "--repo", repo_o], stdin="q2: wood\n")
own_o2 = epic.read_rulings(repo_o, fid_o)[-1]
human_o, batch_o = cli._overruled_answer(flow_o2, "q2")
h.test_result("a human answer's decision records the batch it was given in",
              human_o is True and bool(batch_o) and batch_o == own_o2.get("batch") and batch_o.startswith("plan:"),
              "%s %s %s" % (human_o, batch_o, own_o2))
rc_o, out_o, err_o = call(["overrule", "2", "q2", "brick", "--repo", repo_o, "--reason", "damp site"])
rows_o = epic.read_rulings(repo_o, fid_o)
active_o = _active_ids(repo_o, fid_o)
h.test_result("overruling a human answer replaces that batch's ruling and no other batch's",
              rc_o == 0 and own_o2["id"] not in active_o and old_o2 in active_o and rows_o[-1].get("answer") == "brick"
              and rows_o[-1]["id"] in active_o and rows_o[-1].get("batch") == batch_o, out_o + err_o + str(active_o))
h.test_result("a question with no decision on file is treated as the human's, with no batch filter",
              cli._overruled_answer(flow_o2, "q-never-asked") == (True, None), "")

# 2A: a failing matcher call is retried after a wait, a bounded number of times, and said twice only.
repo_y, fid_y, doc_y = _parked_pair("matcher-retry")
flow_y1 = FlowDir.find(repo_y, 1)
calls_y = []
real_model_call = questions.model_call


def failing_call(ctx, spec):
    calls_y.append(spec.label)
    raise FlowStop("runner", "the matcher is down")


def journal_y():
    return (flow_y1.path / "journal.md").read_text() if (flow_y1.path / "journal.md").exists() else ""


def sweep_y(at):
    before = len(calls_y)
    out = epic.sweep(fleet.load_fleet(fid_y), context.build, record_launch, now=at)
    return out, len(calls_y) - before


questions.model_call = failing_call
try:
    lines_y1, n_y1 = sweep_y(1000.0)
    tries_y1 = open_cards(repo_y, 1)[0].get("epic_tries") or {}
    lines_y2, n_y2 = sweep_y(1030.0)
    lines_y3, n_y3 = sweep_y(1061.0)
    tries_y3 = open_cards(repo_y, 1)[0].get("epic_tries") or {}
    sweep_y(1122.0)
    lines_y5 = []
    for at_y in (1183.0, 1244.0):
        lines_y5, _ = sweep_y(at_y)
    tries_y5 = open_cards(repo_y, 1)[0].get("epic_tries") or {}
    lines_y6, n_y6 = sweep_y(99999.0)
    unchecked_y = epic.unchecked(fleet.load_fleet(fid_y))
    journaled_y = journal_y().count("could not be checked")
    with contextlib.redirect_stderr(io.StringIO()):
        epic.add_ruling(repo_y, fid_y, {"source": "stated", "answer_text": "a new rule"})
    unchecked_y_new = epic.unchecked(fleet.load_fleet(fid_y))
    lines_y7, n_y7 = sweep_y(100000.0)
    tries_y7 = open_cards(repo_y, 1)[0].get("epic_tries") or {}
finally:
    questions.model_call = real_model_call
h.test_result("a failed matcher call is counted on the card, logged once, and the card stays unchecked",
              n_y1 == 2 and tries_y1.get("count") == 1 and any("#1 q1" in ln and "will retry" in ln for ln in lines_y1)
              and not open_cards(repo_y, 1)[0].get("epic_checked"), "%s %s %s" % (n_y1, tries_y1, lines_y1))
h.test_result("a failed card is not tried again inside the wait", (n_y2, lines_y2) == (0, []), "%s %s" % (n_y2, lines_y2))
h.test_result("after the wait it is tried again, without another log line",
              n_y3 == 2 and tries_y3.get("count") == 2 and lines_y3 == [], "%s %s %s" % (n_y3, tries_y3, lines_y3))
h.test_result("the last allowed try says the card is left for the human",
              tries_y5.get("count") == em.MATCHER_MAX_TRIES
              and any("#1 q1" in ln and "after 5 tries" in ln for ln in lines_y5), "%s %s" % (tries_y5, lines_y5))
h.test_result("after the last try no more matcher calls are made and the ticket no longer counts as unchecked",
              (n_y6, lines_y6, unchecked_y) == (0, [], []), "%s %s %s" % (n_y6, lines_y6, unchecked_y))
h.test_result("only the first and the last failure are journaled",
              journaled_y == 2, journal_y()[-600:])
h.test_result("a new ruling starts the tries again",
              unchecked_y_new == [1, 2] and n_y7 == 2 and tries_y7.get("count") == 1
              and any("will retry" in ln for ln in lines_y7), "%s %s %s" % (unchecked_y_new, n_y7, tries_y7))
NO_MATCH = {"role": "epic_matcher",
            "output": {"ruling_id": "", "option_id": "", "confidence": "none", "reason": "nothing decides it"}}
script([], default=NO_MATCH)
epic.sweep(fleet.load_fleet(fid_y), context.build, record_launch, now=200000.0)
card_y = open_cards(repo_y, 1)[0]
h.test_result("a check that works clears the failed tries and marks the card checked",
              "epic_tries" not in card_y and card_y.get("epic_checked") == 2, str(card_y.get("epic_checked")))

# The matcher call failing with an OSError or a ValueError is a failed check, not a crash.
ctx_y = context.build(flow_y1)
view_y = {"id": "q1", "kind": "architecture", "question": "wall?", "context": "", "options": []}
rulings_y = epic.active_rulings(epic.read_rulings(repo_y, fid_y))
for exc_y in (OSError("no binary"), ValueError("bad json")):
    def raising_call(ctx, spec, exc=exc_y):
        raise exc
    questions.model_call = raising_call
    try:
        got_y = em.judge_checked(ctx_y, rulings_y, view_y, "apply", journal=False)
    except Exception as raised:
        got_y = raised
    finally:
        questions.model_call = real_model_call
    h.test_result("a matcher call that raises %s is reported as a check that did not run" % type(exc_y).__name__,
                  got_y == (None, None, False), repr(got_y))

# 3A: the fleet restarts one ticket at most twice per stop class, then puts the stop to the human.
proj_c, repo_c, fid_c = _fresh_epic("restart-cap", "6")
call(["run", "6", "--repo-root", str(proj_c), "--title", "Wall 6"])
doc_c = fleet.load_fleet(fid_c)
doc_c["healed"] = {"6:limit:an-earlier-stop": "2026-01-01T00:00:00+00:00"}
h.test_result("one earlier restart leaves room for one more",
              status(repo_c, 6) == "stopped" and fleet.heal_count(doc_c, 6, "limit") == 1
              and fleet.will_heal(doc_c, 6, "limit"), str(status(repo_c, 6)))
doc_c["healed"]["6:limit:another-stop"] = "2026-01-02T00:00:00+00:00"
doc_c["healed"]["6:answered:x"] = 1  # another kind of heal for the same ticket does not count
os.environ["FLOW3_FLEET_COOLOFF"] = "0"
LAUNCHED[:] = []
h.test_result("after two restarts for a stop class the fleet does not restart the ticket again",
              fleet.heal_count(doc_c, 6, "limit") == fleet.MAX_AUTO_RESUMES == 2 and not fleet.will_heal(doc_c, 6, "limit")
              and not fleet.heal_pending(doc_c) and fleet._auto_resume(doc_c, 3, {}, record_launch) == 0
              and LAUNCHED == [], str(LAUNCHED))
data_c = epic.board(doc_c)
stop_c = next((s for s in data_c["stops"] if s["issue"] == 6), {})
h.test_result("the capped stop is put to the human and says the fleet will not restart it",
              stop_c.get("healing") is False and stop_c.get("key") in data_c["keys"] and 6 not in data_c["moving"]
              and "restarted this ticket 2 times after a limit stop and will not again" in str(stop_c.get("reason")),
              str(stop_c))

# 4A: more unseen rulings than one prompt holds are carried to the next pass, oldest first.
repo_w, fid_w, doc_w = _parked_pair("prompt-window")
with contextlib.redirect_stderr(io.StringIO()):
    for i_w in range(21):
        epic.add_ruling(repo_w, fid_w, _answered_row("some-other-flow", 3, "w%d" % i_w, "plan:w"))
script([], default=NO_MATCH)
lines_w1 = epic.sweep(fleet.load_fleet(fid_w), context.build, record_launch)
prompts_w1 = [c["prompt"] for c in matcher_calls()]
checked_w1 = [open_cards(repo_w, n)[0].get("epic_checked") for n in (1, 2)]
unchecked_w1 = epic.unchecked(fleet.load_fleet(fid_w))
h.test_result("a card shown the oldest 20 of 22 rulings is marked checked only up to the last one shown",
              len(prompts_w1) == 2 and all('"R20"' in p and '"R1"' in p and '"R21"' not in p for p in prompts_w1)
              and checked_w1 == [20, 20] and unchecked_w1 == [1, 2], "%s %s %s" % (checked_w1, unchecked_w1, lines_w1))
script([], default=NO_MATCH)
epic.sweep(fleet.load_fleet(fid_w), context.build, record_launch)
prompts_w2 = [c["prompt"] for c in matcher_calls()]
h.test_result("the next pass shows the rulings left out and the card is then checked in full",
              len(prompts_w2) == 2 and all('"R21"' in p and '"R22"' in p and '"R20"' not in p for p in prompts_w2)
              and [open_cards(repo_w, n)[0].get("epic_checked") for n in (1, 2)] == [22, 22]
              and epic.unchecked(fleet.load_fleet(fid_w)) == [], str(len(prompts_w2)))
shown_w, covered_w = em._window([{"id": "R1", "source": "stated"}] + [{"id": "R%d" % n, "source": "answer"}
                                                                      for n in (9, 2, 5)])
h.test_result("a ledger that fits one prompt is shown whole", len(shown_w) == 4 and covered_w == 0, str(covered_w))

# 5A: an answer in the human's own words is shown beside a question, never applied to it.
repo_x5, fid_x5, doc_x5 = _parked_pair("free-text")
with contextlib.redirect_stderr(io.StringIO()):
    free_x5 = epic.add_ruling(repo_x5, fid_x5, _answered_row("some-other-flow", 3, "free", "plan:f", answer="",
                                                             text="Use timber everywhere", options=False))
script([match("q1", "high", ruling=free_x5), match("q2", "high", ruling=free_x5)])
LAUNCHED[:] = []
lines_x5 = epic.sweep(fleet.load_fleet(fid_x5), context.build, record_launch)
card_x5 = (open_cards(repo_x5, 1) or [{}])[0]
h.test_result("a free-text ruling matched with high confidence leaves the card open with the ruling as a note",
              (card_x5.get("earlier") or {}).get("ruling_id") == free_x5 and len(open_cards(repo_x5, 2)) == 1
              and LAUNCHED == [] and not any("answered" in ln for ln in lines_x5), "%s %s" % (card_x5.get("earlier"), lines_x5))
wood_x5 = {"id": "wood", "label": "Wood", "consequence": ""}
h.test_result("only a ruling with a chosen option that agrees may answer a question outright",
              not em._may_apply("architecture", _answered_row("f", 3, "q", "b", answer="", options=False), wood_x5)
              and em._may_apply("architecture", _answered_row("f", 3, "q", "b"), wood_x5)
              and not em._may_apply("architecture", _answered_row("f", 3, "q", "b", answer="brick"), wood_x5)
              and em._may_apply("architecture", {"id": "R1", "source": "stated", "answer_text": "wood"}, wood_x5), "")

# A parked ticket with no question on file is not shown as "answered but not resumed".
repo_e, fid_e, doc_e = _parked_pair("empty-batch")
flow_e = FlowDir.find(repo_e, 1)
batch_e = questions.open_batch(flow_e)
batch_e["cards"] = []
questions._save_batch(flow_e, batch_e)
os.environ["FLOW3_FLEET_GRACE"] = "0"
data_e = epic.board(fleet.load_fleet(fid_e))
os.environ.pop("FLOW3_FLEET_GRACE", None)
row_e = next((t for t in data_e["tickets"] if t["issue"] == 1), {})
h.test_result("a parked ticket with an empty batch is noted as waiting and is not a stop",
              row_e.get("note") == "waiting, with no questions on file"
              and not any(s["issue"] == 1 for s in data_e["stops"]) and 1 not in data_e.get("moving", []),
              "%s %s" % (row_e, data_e["stops"]))

# A row that is JSON but not a ruling is skipped, named, and its id is never handed out again.
proj_b, repo_b, fid_b = _fresh_epic("malformed-row", "1", outside=False)
ledger_b = er._rulings_path(repo_b, fid_b)
ledger_b.parent.mkdir(parents=True, exist_ok=True)
ledger_b.write_text(json.dumps({"id": "R1", "source": "stated", "answer_text": "one"}) + "\n"
                    + json.dumps({"id": "X9", "source": "stated", "answer_text": "bad id"}) + "\n"
                    + json.dumps({"id": "R3", "source": "guess", "answer_text": "bad source"}) + "\n")
err_b = io.StringIO()
with contextlib.redirect_stderr(err_b):
    rows_b = epic.read_rulings(repo_b, fid_b)
    new_b = epic.add_ruling(repo_b, fid_b, {"source": "stated", "answer_text": "four"})
h.test_result("malformed ledger rows are skipped and named by line",
              [r.get("id") for r in rows_b] == ["R1"] and "malformed row on line 2" in err_b.getvalue()
              and "malformed row on line 3" in err_b.getvalue(), err_b.getvalue())
h.test_result("a new ruling does not reuse a malformed row's id", new_b == "R4", str(new_b))

# The supervisor's mark never waits on a batch someone else is writing.
repo_k, fid_k, doc_k = _parked_pair("mark-lock")
flow_k = FlowDir.find(repo_k, 1)
import threading  # noqa: E402
done_k = []
with nonblocking_flock(flow_k.path / "questions.lock"):
    thread_k = threading.Thread(target=lambda: done_k.append(questions.mark_epic_checked(flow_k, 7)), daemon=True)
    thread_k.start()
    thread_k.join(5)
    returned_k = not thread_k.is_alive()
h.test_result("mark_epic_checked returns at once and marks nothing while the batch lock is held",
              returned_k and done_k == [None] and not open_cards(repo_k, 1)[0].get("epic_checked"),
              "%s %s" % (returned_k, done_k))
questions.mark_epic_checked(flow_k, 7)
h.test_result("with the lock free it marks the open cards", open_cards(repo_k, 1)[0].get("epic_checked") == 7, "")

# -- Consensus tests (#693) --
# Test 34: epic board's output data and rendered text include "DECIDED BY THE PANEL" section
# with consensus rows, overrule line, and overruled rows are not listed

from scripts.flow3 import principles  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

proj_cons, repo_cons, fid_cons = _fresh_epic("epic-consensus", "1")
script([])
call(["run", "1", "--repo-root", str(proj_cons), "--title", "Wall 1"])
flow_cons = FlowDir.find(repo_cons, 1)
# Two answers decided by the panel, written through the real decision writer
for qid_c in ("q_cons", "q_over"):
    card_c = {"id": qid_c, "decision": "Use consensus for %s?" % qid_c, "kind": "architecture",
              "options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]}
    record.write_decision(flow_cons, card_c, Answer(question_id=qid_c, option_id="yes", text="Yes",
                                                    source="consensus", reason="Panel agrees 3/3",
                                                    consensus_experts=("alice", "bob", "carol")), "plan")
# The human overrules one of them
principles.mark_overruled(repo_cons, flow_cons.name, "q_over", "no", "Need a different approach")

# Load the fleet and get the board data
board_data = epic.board(fleet.load_fleet(fid_cons))
h.test_result("Test 34: epic board data includes panel_decided key",
              "panel_decided" in board_data, str(board_data.keys()))
h.test_result("Test 34: panel_decided lists the consensus row that was not overruled",
              [row.get("question_id") for row in board_data.get("panel_decided", [])] == ["q_cons"],
              str(board_data.get("panel_decided", [])))

# Check that the rendered output includes the section
rendered = epic.render(board_data)
h.test_result("Test 34: rendered board includes 'DECIDED BY THE PANEL' section",
              "DECIDED BY THE PANEL" in rendered, rendered)
h.test_result("Test 34: rendered board includes overrule command for consensus rows",
              "overrule 1 q_cons <no>" in rendered, rendered)
h.test_result("Test 34: the overruled consensus row is not listed on the board",
              "q_over" not in rendered, rendered)

# Test 34b: when the decision log cannot be read, the board shows a note row instead of failing open silently
from scripts.flow3 import panel_decided  # noqa: E402

_real_overruled_ids = panel_decided.overruled_ids
panel_decided.overruled_ids = lambda repo, flow_name: (set(), "the decision log could not be read, so overrules "
                                                       "are not reflected here: boom")
try:
    rendered_err = epic.render(epic.board(fleet.load_fleet(fid_cons)))
finally:
    panel_decided.overruled_ids = _real_overruled_ids
h.test_result("Test 34b: the board shows the read-error note under DECIDED BY THE PANEL",
              "#1 note: the decision log could not be read" in rendered_err, rendered_err)

# ---- an unreadable ticket is listed as unreadable on the board (not as its state.json state) ----
from scripts.flow3 import epic_board as eb  # noqa: E402


def _edit_json(path, fn):
    doc_e = json.loads(path.read_text())
    fn(doc_e)
    path.write_text(json.dumps(doc_e))


# A parked ticket whose events.jsonl is corrupt: state.json is fine, so classify still says parked.
repo_e, fid_e, _doc_e = _parked_pair("board-unreadable-events")
(FlowDir.find(repo_e, 1).path / "events.jsonl").write_text(
    '{"ts": "2026-01-01T00:00:00+00:00", "kind": "start"}\n{"ts": "2026-01-0')
text_e = epic.render(epic.board(fleet.load_fleet(fid_e)))
line_e = next((ln for ln in text_e.splitlines() if ln.startswith("  #1 ")), "")
h.test_result("a parked ticket with a corrupt events.jsonl renders as 'unreadable: <error>'",
              "unreadable: " in line_e and line_e.partition("unreadable: ")[2].strip() != ""
              and "parked" not in line_e, text_e)
h.test_result("the board header counts that ticket as '1 unreadable'", "1 unreadable" in text_e, text_e)

# An epic whose only ticket has a corrupt state.json: the header must not read 'Tickets: none'.
proj_o1, repo_o1, fid_o1 = _fresh_epic("corrupt-only-ticket", "1")
call(["run", "1", "--repo-root", str(proj_o1), "--title", "Wall 1"])
(FlowDir.find(repo_o1, 1).path / "state.json").write_text("{ not json")
text_o1 = epic.render(epic.board(fleet.load_fleet(fid_o1)))
h.test_result("an epic whose only ticket has a corrupt state.json does not read 'Tickets: none'",
              "Tickets: none" not in text_o1 and "1 unreadable" in text_o1, text_o1)

# Question cards with the wrong shape: themes 5, and a card with no id. Each ticket is listed unreadable.
repo_b, fid_b, _doc_b = _parked_pair("board-bad-cards")


def _damage_cards(repo, issue, fn):
    path = FlowDir.find(repo, issue).path / "questions.json"
    batch_b = json.loads(path.read_text())
    fn(batch_b["cards"])
    path.write_text(json.dumps(batch_b))


_damage_cards(repo_b, 1, lambda cards: cards[0].__setitem__("themes", 5))
_damage_cards(repo_b, 2, lambda cards: cards[0].pop("id"))
err_b = None
data_b = None
text_b = ""
try:
    data_b = epic.board(fleet.load_fleet(fid_b))
    text_b = epic.render(data_b)
except Exception as exc:
    err_b = repr(exc)
rows_b = {int(r["issue"]): r for r in (data_b or {}).get("tickets") or []}
h.test_result("bad question cards (themes 5, no id) do not stop the board or its render", err_b is None, str(err_b))
h.test_result("the tickets with themes 5 and with no card id are listed as unreadable",
              rows_b.get(1, {}).get("status") == "unreadable" and rows_b.get(2, {}).get("status") == "unreadable",
              str(rows_b))
h.test_result("the healthy ticket beside them still renders its row",
              any(ln.startswith("  #3 ") and "Wall 3" in ln for ln in text_b.splitlines()), text_b)

# A ticket that fails partway (corrupt questions.json after its rulings were read) adds nothing to the board.
repo_p, fid_p, _doc_p = _parked_pair("partial-ticket")
(FlowDir.find(repo_p, 1).path / "questions.json").write_text(json.dumps({"status": "open", "cards": 1}))
_real_reused_p = eb._reused_from
eb._reused_from = lambda flow, issue: ([{"issue": issue, "question_id": "q1", "decision": "d", "answer": "a",
                                         "ruling_id": "R1", "reason": "", "options": []}] if issue == 1
                                       else _real_reused_p(flow, issue))
try:
    data_p = eb.board(fleet.load_fleet(fid_p))
finally:
    eb._reused_from = _real_reused_p
row_p = next((r for r in data_p["tickets"] if int(r["issue"]) == 1), {})
h.test_result("a ticket that fails partway leaves no reused or panel-decided rows, and shows as unreadable",
              all(int(r.get("issue") or 0) != 1 for r in data_p["reused"] + data_p["panel_decided"])
              and row_p.get("status") == "unreadable", str(data_p["reused"]) + str(row_p))

# r1-27: a ruling on file and a ticket whose state.json has "flow": null. The healthy parked ticket still settles.
repo_y, fid_y, _doc_y = _parked_pair("settle-flow-null")
_edit_json(FlowDir.find(repo_y, 1).path / "state.json", lambda d: d.__setitem__("flow", None))
doc_y = fleet.load_fleet(fid_y)
data_y = None
err_y = None
try:
    data_y = epic.board(doc_y)
except Exception as exc:
    err_y = repr(exc)
h.test_result("a wrong-typed flow does not stop the board", err_y is None, str(err_y))
h.test_result("the healthy parked ticket is still in settling when another ticket's flow block is wrong-typed",
              2 in (data_y or {}).get("settling", []), str((data_y or {}).get("settling")))
script([match("q2", "low")])
sweep_err_y = None
try:
    epic.sweep(doc_y, context.build, record_launch)
except Exception as exc:
    sweep_err_y = repr(exc)
h.test_result("sweep does not raise when a ticket's flow block is wrong-typed", sweep_err_y is None, str(sweep_err_y))

h.summarize_and_exit()
