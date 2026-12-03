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


def make_repo(name, extra_yaml=""):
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
    cfg.write_text('provider: "local"\ncheck:\n  full: "true"\n' + extra_yaml)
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

proj = make_repo("house")
REPO = repoconfig.repo_name(proj)
rc, out, err = call(["doctor", "--repo-root", str(proj)])
h.test_result("doctor passes in the sandbox", rc == 0, out + err)

# ---- config ----------------------------------------------------------------------------------------------
cfg = repoconfig.load(proj)
h.test_result("questions.epic_answers defaults to apply", cfg.questions_epic_answers == "apply",
              cfg.questions_epic_answers)
h.test_result("the rendered flow.yaml carries epic_answers", 'epic_answers: "apply"' in repoconfig.render(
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

h.summarize_and_exit()
