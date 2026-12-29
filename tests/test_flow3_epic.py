#!/usr/bin/env python3
"""
The Flow v3 epic layer (docs/tower/USING.md "Epics"): the rulings ledger, the matcher and the sweep, over the
group one epic ticket defines. Stages are fakes defined here; the matcher's model call is the fake claude
binary. Nothing is launched for real: every detached launch is recorded instead.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-epic-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)
os.environ.pop("FLOW3_STAGES", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import cli, context, detach, epic, questions, record, repoconfig, tickets  # noqa: E402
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
    seeded_repo(TMP, origin, clone, {"README.md": "hi\n"}, set_head=True)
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


detach.launch_detached = record_launch

EPIC = 100
GID = "epic-100"


def make_group(repo, issues):
    tickets.add(repo, EPIC, "Epic", requires=list(issues), kind="epic")


def group(repo):
    return epic.group_doc(repo, EPIC)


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

# ---- the epic group and its ledger -----------------------------------------------------------------------
for n in (1, 2, 3, 4, 5):
    ASK[n] = question(n)
ASK[5] = question(5, kind="risk")
make_group(REPO, (1, 2, 3, 4, 5))
doc = group(REPO)
h.test_result("a ticket belongs to the group of the epic that requires it",
              (epic.group_of(REPO, 2) or {}).get("id") == GID and epic.group_of(REPO, 99) is None, "")
h.test_result("a new group has no rulings", epic.read_rulings(REPO, GID) == [], "")

# ---- no rulings: no matcher call, and the same question is asked in three tickets -------------------------
script([])
for n in (1, 2, 3):
    rc, out, err = call(["run", str(n), "--repo-root", str(proj), "--title", "Wall %d" % n])
h.test_result("three tickets park on the same question", [status(REPO, n) for n in (1, 2, 3)] == ["waiting_human"] * 3,
              str([status(REPO, n) for n in (1, 2, 3)]) + err)
h.test_result("with no rulings the matcher is never called", matcher_calls() == [], str(matcher_calls()))

# ---- an answer becomes a ruling --------------------------------------------------------------------------
LAUNCHED[:] = []
rc, out, err = call(["answer", "1", "--repo", REPO], stdin="q1: wood\n")
rows = epic.read_rulings(REPO, GID)
h.test_result("answering a card writes ruling R1",
              rc == 0 and len(rows) == 1 and rows[0]["id"] == "R1" and rows[0]["answer"] == "wood"
              and rows[0]["issue"] == 1 and rows[0]["source"] == "answer" and rows[0]["kind"] == "architecture",
              out + err + str(rows))
h.test_result("the answer sends the ticket on", ["drive", REPO, "1", "answered"] in LAUNCHED, str(LAUNCHED))
h.test_result("the other parked tickets are now unchecked", epic.unchecked(doc) == [2, 3], str(epic.unchecked(doc)))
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
text = questions.render_md(questions.open_batch(FlowDir.find(REPO, 3)))
h.test_result("the open card shows the earlier answer", "You answered something like this earlier in this epic" in text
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
active = epic.active_rulings(epic.read_rulings(REPO, GID))
view = {"id": "j1", "kind": "architecture", "question": "Material?", "context": "",
        "options": [{"id": "wood", "label": "Wood", "consequence": ""}]}
script([match("j1", "high")])
a, note = epic.judge(ctx3, active, view, "suggest")
h.test_result("suggest mode never applies, even at high confidence",
              a is None and note is not None and note["option_id"] == "wood", str(note))
script([match("j1", "high")])
a, note = epic.judge(ctx3, active, view, "off")
h.test_result("off mode makes no call", a is None and note is None and matcher_calls() == [], "")
from scripts.flow3 import epic_matcher as _em_view  # noqa: E402

mine = {"id": "j1", "kind": "architecture", "question": "Material?", "must_ask": True,
        "options": [{"id": "wood", "label": "Wood", "consequence": ""}]}
card_mine = questions.build_card(ctx3, "plan", mine, purpose="p")
for source, human_view in (("question", _em_view.view_of_question(mine)),
                           ("open card", _em_view._view_of_card(card_mine))):
    script([match("j1", "high")])
    a, note = epic.judge(ctx3, active, human_view, "apply")
    h.test_result("a must-ask %s is never answered from a ruling, only annotated" % source,
                  a is None and note is not None and note["option_id"] == "wood", "%s %s" % (a, note))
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
rc, out, err = call(["epic", "rule", REPO, "100", "Every", "wall", "is", "wood"])
rows = epic.read_rulings(REPO, GID)
h.test_result("epic rule records a stated rule", rc == 0 and rows[-1]["source"] == "stated"
              and rows[-1]["answer_text"] == "Every wall is wood" and rows[-1]["id"] == "R2", out + err)
rc, out, err = call(["epic", "rule", REPO, "100"], stdin="   \n")
h.test_result("an empty rule is refused", rc == 1, out + err)
h.test_result("a new rule makes the open cards unchecked again", epic.unchecked(doc) == [3, 5], str(epic.unchecked(doc)))
rid = epic.note_overrule(FlowDir.find(REPO, 1), "q1", "brick", "the site is damp")
active = epic.active_rulings(epic.read_rulings(REPO, GID))
h.test_result("overruling your own answer replaces its ruling",
              rid == "R3" and [r["id"] for r in active] == ["R2", "R3"] and active[-1]["answer"] == "brick"
              and active[-1]["answer_text"] == "Brick", str(active))
h.test_result("overruling an answer the matcher applied leaves the ledger alone",
              epic.note_overrule(FlowDir.find(REPO, 2), "q2", "brick", "x") is None
              and len(epic.read_rulings(REPO, GID)) == 3, "")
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
rc, out, err = call(["answer", "3", "--repo", REPO], stdin="q3: brick\n")
rows = epic.read_rulings(REPO, GID)
h.test_result("each answer adds one ruling", rc == 0 and rows[-1]["id"] == "R4" and rows[-1]["issue"] == 3, out + err)

# ---- ledger ids, concurrent appenders, sweep failures, unreadable tickets, rule text ---------------------
import threading  # noqa: E402


def _fresh_epic(name, issues, outside=True):
    # outside=False: the committed flow.yaml alone, for tests that never run a sweep or a trust-widening value.
    proj_n = make_repo(name, APPLY_YAML, outside_yaml=('provider: "local"\ncheck:\n  full: "true"\n' + APPLY_YAML)
                       if outside else None)
    repo_n = repoconfig.repo_name(proj_n)
    call(["doctor", "--repo-root", str(proj_n)])
    make_group(repo_n, issues)
    return proj_n, repo_n, GID


def _parked_pair(name):
    # Tickets 1 and 2 park with open cards; ticket 3 is answered, so the ledger holds one ruling (R1).
    proj_n, repo_n, gid_n = _fresh_epic(name, (1, 2, 3))
    script([])
    for n in (1, 2, 3):
        call(["run", str(n), "--repo-root", str(proj_n), "--title", "Wall %d" % n])
    call(["answer", "3", "--repo", repo_n], stdin="q3: wood\n")
    return repo_n, gid_n, group(repo_n)


# Review r1-2: reusers scans finished split parts, at any depth, of a split parent the epic requires; a part that
# belongs to another live epic is not named.
from scripts.flow3 import split_record as _sr_r12  # noqa: E402
from scripts.flow3.types import Answer as _Answer_r12  # noqa: E402

proj_r12, repo_r12, gid_r12 = _fresh_epic("reusers-split-parts", (5,), outside=False)
tickets.add(repo_r12, 6, "Part 6")
tickets.add(repo_r12, 7, "Part 7")
tickets.add(repo_r12, 8, "Nested part 8")
tickets.add(repo_r12, 9, "Other epic's part 9")
tickets.add(repo_r12, 200, "Other epic", requires=[9], kind="epic")
for _n, _kids in ((5, [6, 7, 9]), (7, [8])):
    _sr_r12.write(repo_r12, {"parent": _n, "parent_flow": "", "group_id": "epic-%d" % _n,
                             "children": [{"number": k, "title": "part %d" % k, "depends_on": None} for k in _kids],
                             "decided_text": {}, "rulings": [], "directions": []})
tickets.set_state(repo_r12, 6, "done")
tickets.set_state(repo_r12, 8, "done")
for _n in (6, 8, 9):
    FlowDir.create(repo_r12, _n, "Part %d" % _n, proj_r12)
    record.write_decision(FlowDir.find(repo_r12, _n), {"options": [{"id": "wood", "label": "Wood"}]},
                          _Answer_r12(question_id="q%d" % _n, option_id="wood", text="Wood", source="epic",
                                      ruling_id="R1"), "plan")
doc_r12 = epic.group_doc(repo_r12, 100)
named_r12 = sorted({r["issue"] for r in epic.reusers(doc_r12, "R1")})
h.test_result("a done split part and a done nested part of a required split parent are named",
              named_r12 == [6, 8], str(named_r12))
h.test_result("a part of a split parent owned by another live epic is not named",
              9 not in named_r12, str(named_r12))

# D14: ledger ids survive a corrupt line and the version is the largest suffix.
proj_i, repo_i, gid_i = _fresh_epic("ledger-ids", (1,), outside=False)
ledger_i = Path(epic.epic_dir(repo_i, gid_i)) / "rulings.jsonl"
ledger_i.parent.mkdir(parents=True, exist_ok=True)
ledger_i.write_text(json.dumps({"id": "R1", "source": "stated", "answer_text": "one"}) + "\n"
                    + "{not json\n"
                    + json.dumps({"id": "R5", "source": "stated", "answer_text": "five"}) + "\n")
skipped_i = io.StringIO()
with contextlib.redirect_stderr(skipped_i):
    rows_i = epic.read_rulings(repo_i, gid_i)
h.test_result("a corrupt ledger line is skipped and the good rows are kept",
              [r.get("id") for r in rows_i] == ["R1", "R5"], str(rows_i))
h.test_result("the skipped ledger line is named on stderr by its line number",
              "skipped unreadable line 2" in skipped_i.getvalue() and "rulings.jsonl" in skipped_i.getvalue(),
              skipped_i.getvalue())
h.test_result("the ledger version is the largest id suffix", epic.ledger_version(rows_i) == 5,
              str(epic.ledger_version(rows_i)))
with contextlib.redirect_stderr(io.StringIO()):
    new_i = epic.add_ruling(repo_i, gid_i, {"source": "stated", "answer_text": "six"})
    ids_i = [r.get("id") for r in epic.read_rulings(repo_i, gid_i)]
h.test_result("the next id is one past the largest suffix and duplicates no existing id",
              new_i == "R6" and len(ids_i) == len(set(ids_i)) and ids_i.count("R6") == 1, str(ids_i))

# D14: concurrent appenders get distinct ids and every row is kept.
proj_c, repo_c, gid_c = _fresh_epic("ledger-threads", (1,), outside=False)
made_c = []
errors_c = []
made_lock = threading.Lock()


def _append_one(i):
    try:
        rid = epic.add_ruling(repo_c, gid_c, {"source": "stated", "answer_text": "rule %d" % i})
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
    rows_c = epic.read_rulings(repo_c, gid_c)
h.test_result("concurrent appenders all get distinct ids",
              not errors_c and len(made_c) == 8 and len(set(made_c)) == 8, str(errors_c) + str(made_c))
h.test_result("every concurrent append is in the ledger",
              len(rows_c) == 8 and sorted(r.get("id") for r in rows_c) == sorted(made_c), str(rows_c))

# D27: one ticket's failure does not stop the sweep, and it is not retried at the same ledger version.
repo_s, gid_s, doc_s = _parked_pair("sweep-fail")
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
repo_m, gid_m, doc_m = _parked_pair("mark-fail")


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
repo_x, gid_x, doc_x = _parked_pair("max-calls")
script([match("q1", "low"), match("q2", "low")])
before_x = len(matcher_calls())
epic.sweep(doc_x, context.build, record_launch, max_calls=1)
h.test_result("max_calls caps the matcher calls in one sweep and leaves the rest unchecked",
              len(matcher_calls()) - before_x == 1 and len(epic.unchecked(group(repo_x))) == 1,
              str(len(matcher_calls()) - before_x))

# D29: one unreadable ticket does not stop the others being seen as unchecked.
repo_u, gid_u, doc_u = _parked_pair("unreadable")
real_find_u = FlowDir.find
orig_dict_find_u = vars(FlowDir)["find"]


def find_broken_two(*args, **kwargs):
    if len(args) >= 2 and str(args[1]) == "2":
        raise ValueError("flow state unreadable")
    return real_find_u(*args, **kwargs)


FlowDir.find = find_broken_two
try:
    seen_u = epic.unchecked(doc_u)
except Exception as exc:
    seen_u = repr(exc)
finally:
    setattr(FlowDir, "find", orig_dict_find_u)
h.test_result("a ticket whose flow cannot be read is skipped and the others are still unchecked", seen_u == [1],
              str(seen_u))

# D28: rule text is stripped; blank text is refused.
h.test_result("a stated rule is stripped of surrounding space", epic.check_rule_text("  brick  ") == "brick", "")
try:
    epic.check_rule_text("   ")
    blank_refused = False
except epic.RuleError:
    blank_refused = True
h.test_result("blank rule text raises RuleError", blank_refused, "")

# D8: a ticket that is done is no longer in the epic's group.
proj_f, repo_f, gid_f = _fresh_epic("finished", (8,))
tickets.add(repo_f, 8, "Wall 8")
call(["run", "8", "--repo-root", str(proj_f), "--title", "Wall 8"])
before_f = epic.group_of(repo_f, 8)
h.test_result("a ticket still open is in the epic's group", (before_f or {}).get("id") == gid_f, str(before_f))
call(["merge", "8", "--repo", repo_f, "--merge", "--wait"])
h.test_result("the merged ticket is done", status(repo_f, 8) == "done", str(status(repo_f, 8)))
tickets.set_state(repo_f, 8, "done")  # what Tower records for a finished flow
h.test_result("a done ticket is not returned by group_of", epic.group_of(repo_f, 8) is None,
              str(epic.group_of(repo_f, 8)))

# Round 3 follow-up: a torn ledger line, an overrule keyed to its batch, and each module importable first.
from scripts.flow3 import epic_rulings as er  # noqa: E402
proj_t, repo_t, gid_t = _fresh_epic("torn-line", (1,), outside=False)
with contextlib.redirect_stderr(io.StringIO()):
    epic.add_ruling(repo_t, gid_t, {"source": "stated", "answer_text": "before the tear"})
with open(str(er._rulings_path(repo_t, gid_t)), "a") as torn_fh:
    torn_fh.write('{"id": "R2", "source": "answer", "answer_text": "half a row')  # no newline: a crash mid-write
with contextlib.redirect_stderr(io.StringIO()):
    epic.add_ruling(repo_t, gid_t, {"source": "stated", "answer_text": "after the tear"})
texts_t = [r.get("answer_text") for r in epic.read_rulings(repo_t, gid_t)]
h.test_result("a row appended after a torn last line is not swallowed by it",
              "after the tear" in texts_t and "before the tear" in texts_t, str(texts_t))

class _FakeFlow:
    name = "fake-1"

    def get(self, key, default=None):
        return {"repo": repo_t, "issue": 1}.get(key, default)

# Batch plan:A answered q1 (R-row); batch plan:B's q1 was applied by the matcher. Overruling plan:B's q1 must not
# supersede plan:A's row.
with contextlib.redirect_stderr(io.StringIO()):
    rid_a = epic.add_ruling(repo_t, gid_t, {"source": "answer", "flow": "fake-1", "issue": 1, "question_id": "q1",
                                             "kind": "architecture", "options": [{"id": "wood", "label": "Wood"},
                                                                                  {"id": "brick", "label": "Brick"}],
                                             "answer": "wood", "answer_text": "Wood", "batch": "plan:A",
                                             "supersedes": "", "question": "wall 1?", "themes": [], "reason": ""})
    epic.note_overrule(_FakeFlow(), "q1", "brick", "changed my mind", "plan:B")
active_t = [r.get("id") for r in epic.active_rulings(epic.read_rulings(repo_t, gid_t))]
h.test_result("an overrule keyed to another batch leaves that batch's ruling in force",
              rid_a in active_t, str(active_t))

# Each epic-layer module imports cleanly when it is the first thing a fresh interpreter loads (D9).
for mod_t in ("epic_rulings", "epic_matcher", "epic", "detach"):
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
repo_o, gid_o, doc_o = _parked_pair("overrule-source")
flow_o1, flow_o2 = FlowDir.find(repo_o, 1), FlowDir.find(repo_o, 2)
with contextlib.redirect_stderr(io.StringIO()):
    old_o1 = epic.add_ruling(repo_o, gid_o, _answered_row(flow_o1.name, 1, "q1", "plan:earlier"))
    old_o2 = epic.add_ruling(repo_o, gid_o, _answered_row(flow_o2.name, 2, "q2", "plan:earlier"))
script([match("q1", "high"), match("q2", "low")])
epic.sweep(group(repo_o), context.build, record_launch)
dec_o1 = next((d for d in record.read_decisions(flow_o1) if d.get("question_id") == "q1"), {})
h.test_result("the matcher answered q1 on ticket 1, and the decision says so",
              (dec_o1.get("answer") or {}).get("source") == "epic" and cli._overruled_answer(flow_o1, "q1")[0] is False,
              str(dec_o1))
count_o = len(epic.read_rulings(repo_o, gid_o))
rc_o, out_o, err_o = call(["overrule", "1", "q1", "brick", "--repo", repo_o, "--reason", "damp site"])
h.test_result("overruling an answer the matcher applied from the epic leaves the ticket's earlier ruling in force and adds none",
              rc_o == 0 and old_o1 in _active_ids(repo_o, gid_o) and len(epic.read_rulings(repo_o, gid_o)) == count_o,
              out_o + err_o)
call(["answer", "2", "--repo", repo_o], stdin="q2: wood\n")
own_o2 = epic.read_rulings(repo_o, gid_o)[-1]
human_o, batch_o = cli._overruled_answer(flow_o2, "q2")
h.test_result("a human answer's decision records the batch it was given in",
              human_o is True and bool(batch_o) and batch_o == own_o2.get("batch") and batch_o.startswith("plan:"),
              "%s %s %s" % (human_o, batch_o, own_o2))
rc_o, out_o, err_o = call(["overrule", "2", "q2", "brick", "--repo", repo_o, "--reason", "damp site"])
rows_o = epic.read_rulings(repo_o, gid_o)
active_o = _active_ids(repo_o, gid_o)
h.test_result("overruling a human answer replaces that batch's ruling and no other batch's",
              rc_o == 0 and own_o2["id"] not in active_o and old_o2 in active_o and rows_o[-1].get("answer") == "brick"
              and rows_o[-1]["id"] in active_o and rows_o[-1].get("batch") == batch_o, out_o + err_o + str(active_o))
h.test_result("a question with no decision on file is treated as the human's, with no batch filter",
              cli._overruled_answer(flow_o2, "q-never-asked") == (True, None), "")

# 2A: a failing matcher call is retried after a wait, a bounded number of times, and said twice only.
repo_y, gid_y, doc_y = _parked_pair("matcher-retry")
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
    out = epic.sweep(group(repo_y), context.build, record_launch, now=at)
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
    unchecked_y = epic.unchecked(group(repo_y))
    journaled_y = journal_y().count("could not be checked")
    with contextlib.redirect_stderr(io.StringIO()):
        epic.add_ruling(repo_y, gid_y, {"source": "stated", "answer_text": "a new rule"})
    unchecked_y_new = epic.unchecked(group(repo_y))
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
epic.sweep(group(repo_y), context.build, record_launch, now=200000.0)
card_y = open_cards(repo_y, 1)[0]
h.test_result("a check that works clears the failed tries and marks the card checked",
              "epic_tries" not in card_y and card_y.get("epic_checked") == 2, str(card_y.get("epic_checked")))

# The matcher call failing with an OSError or a ValueError is a failed check, not a crash.
ctx_y = context.build(flow_y1)
view_y = {"id": "q1", "kind": "architecture", "question": "wall?", "context": "", "options": []}
rulings_y = epic.active_rulings(epic.read_rulings(repo_y, gid_y))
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

# 4A: more unseen rulings than one prompt holds are carried to the next pass, oldest first.
repo_w, gid_w, doc_w = _parked_pair("prompt-window")
with contextlib.redirect_stderr(io.StringIO()):
    for i_w in range(21):
        epic.add_ruling(repo_w, gid_w, _answered_row("some-other-flow", 3, "w%d" % i_w, "plan:w"))
script([], default=NO_MATCH)
lines_w1 = epic.sweep(group(repo_w), context.build, record_launch)
prompts_w1 = [c["prompt"] for c in matcher_calls()]
checked_w1 = [open_cards(repo_w, n)[0].get("epic_checked") for n in (1, 2)]
unchecked_w1 = epic.unchecked(group(repo_w))
h.test_result("a card shown the oldest 20 of 22 rulings is marked checked only up to the last one shown",
              len(prompts_w1) == 2 and all('"R20"' in p and '"R1"' in p and '"R21"' not in p for p in prompts_w1)
              and checked_w1 == [20, 20] and unchecked_w1 == [1, 2], "%s %s %s" % (checked_w1, unchecked_w1, lines_w1))
script([], default=NO_MATCH)
epic.sweep(group(repo_w), context.build, record_launch)
prompts_w2 = [c["prompt"] for c in matcher_calls()]
h.test_result("the next pass shows the rulings left out and the card is then checked in full",
              len(prompts_w2) == 2 and all('"R21"' in p and '"R22"' in p and '"R20"' not in p for p in prompts_w2)
              and [open_cards(repo_w, n)[0].get("epic_checked") for n in (1, 2)] == [22, 22]
              and epic.unchecked(group(repo_w)) == [], str(len(prompts_w2)))
shown_w, covered_w = em._window([{"id": "R1", "source": "stated"}] + [{"id": "R%d" % n, "source": "answer"}
                                                                      for n in (9, 2, 5)])
h.test_result("a ledger that fits one prompt is shown whole", len(shown_w) == 4 and covered_w == 0, str(covered_w))

# 5A: an answer in the human's own words is shown beside a question, never applied to it.
repo_x5, gid_x5, doc_x5 = _parked_pair("free-text")
with contextlib.redirect_stderr(io.StringIO()):
    free_x5 = epic.add_ruling(repo_x5, gid_x5, _answered_row("some-other-flow", 3, "free", "plan:f", answer="",
                                                             text="Use timber everywhere", options=False))
script([match("q1", "high", ruling=free_x5), match("q2", "high", ruling=free_x5)])
LAUNCHED[:] = []
lines_x5 = epic.sweep(group(repo_x5), context.build, record_launch)
card_x5 = (open_cards(repo_x5, 1) or [{}])[0]
h.test_result("a free-text ruling matched with high confidence leaves the card open with the ruling as a note",
              (card_x5.get("earlier") or {}).get("ruling_id") == free_x5 and len(open_cards(repo_x5, 2)) == 1
              and LAUNCHED == [] and not any("answered" in ln for ln in lines_x5), "%s %s" % (card_x5.get("earlier"), lines_x5))
note_x5 = card_x5.get("earlier") or {}
shown_x5 = "\n".join(questions.render_card(card_x5))
h.test_result("the note is marked as the person's own words and names no option, though the matcher named one",
              note_x5.get("free_text") is True and not note_x5.get("option_id")
              and note_x5.get("answer_text") == "Use timber everywhere", str(note_x5))
h.test_result("the card shows them as own words on the other ticket, pointing to no option",
              "your own words on #3" in shown_x5 and "Use timber everywhere" in shown_x5
              and "It points to option" not in shown_x5, shown_x5)
prompts_x5 = [c["prompt"] for c in matcher_calls()]
h.test_result("the matcher is told the ruling is context, not an answer",
              len(prompts_x5) == 2 and all('"free_text": true' in p and "context only" in p for p in prompts_x5), str(prompts_x5)[-900:])

# The same from a typed answer: the words reach the ledger as typed, and a later overrule that picks an option
# makes the ruling an ordinary one.
repo_y5, gid_y5, doc_y5 = _parked_pair("free-text-typed")
call(["answer", "2", "--repo", repo_y5], stdin="q2: timber, but only indoors\n")
typed_y5 = epic.read_rulings(repo_y5, gid_y5)[-1]
h.test_result("a typed answer is kept in the ledger as the person's own words with no option",
              typed_y5.get("free_text") is True and typed_y5.get("answer") == ""
              and typed_y5.get("answer_text") == "timber, but only indoors", str(typed_y5))
rc_y5, out_y5, err_y5 = call(["overrule", "2", "q2", "brick", "--repo", repo_y5, "--reason", "damp site"])
over_y5 = epic.read_rulings(repo_y5, gid_y5)[-1]
h.test_result("overruling it with an option drops the own-words mark",
              rc_y5 == 0 and over_y5.get("answer") == "brick" and "free_text" not in over_y5,
              "%s %s %s" % (over_y5, out_y5, err_y5))
# Words later replaced by an original option on the follow-up or check card stop being shown to the other tickets.
for label_r, reply_r in (("the option picked instead", "q2-words-1: brick"),
                         ("go_ahead on words read as an option", "q2-words-1: go_ahead")):
    repo_r, gid_r, doc_r = _parked_pair("replaced-%s" % reply_r.split()[-1])
    call(["answer", "2", "--repo", repo_r], stdin="q2: brick, I think\n")
    typed_r = epic.read_rulings(repo_r, gid_r)[-1]
    flow_r = FlowDir.find(repo_r, 2)
    script([{"role": "free_text_reader", "output": {
        "option_id": "brick", "instruction": "use brick", "clear": True, "heard": "brick", "plan_instead": "use brick",
        "pivot": "", "directions": []}}])
    with contextlib.redirect_stderr(io.StringIO()):
        questions.settle_typed(context.build(flow_r), str(questions.open_batch(flow_r)["stage"]),
                               lambda card, reading: (questions.FOLLOWUP, ""))
    call(["answer", "2", "--repo", repo_r], stdin=reply_r + "\n")
    rows_r = er.active_rulings(epic.read_rulings(repo_r, gid_r))
    mine_r = [r for r in rows_r if r.get("issue") == 2 and r.get("question_id") == "q2"]
    h.test_result("%s replaces the typed ruling under the original question" % label_r,
                  typed_r.get("free_text") is True and [r.get("answer") for r in mine_r] == ["brick"]
                  and mine_r[0].get("supersedes") == typed_r.get("id") and "free_text" not in mine_r[0],
                  "%s %s" % (typed_r, rows_r))

# A second round of typed words replaces the first, and agreeing to them with no option keeps the second.
repo_w, gid_w, doc_w = _parked_pair("retyped")
call(["answer", "2", "--repo", repo_w], stdin="q2: something in timber\n")
first_w = epic.read_rulings(repo_w, gid_w)[-1]
flow_w = FlowDir.find(repo_w, 2)
unread = {"role": "free_text_reader", "output": {
    "option_id": "", "instruction": "use reclaimed stuff", "clear": True, "heard": "reclaimed", "pivot": "",
    "plan_instead": "use reclaimed stuff", "directions": []}}
for reply_w in ("q2-words-1: no, reclaimed only", "q2-words-2: go_ahead"):
    if "go_ahead" not in reply_w:
        script([unread])
        with contextlib.redirect_stderr(io.StringIO()):
            questions.settle_typed(context.build(flow_w), str(questions.open_batch(flow_w)["stage"]),
                                   lambda card, reading: (questions.FOLLOWUP, ""))
    call(["answer", "2", "--repo", repo_w], stdin=reply_w + "\n")
    if "go_ahead" not in reply_w:
        script([unread])
        with contextlib.redirect_stderr(io.StringIO()):
            questions.settle_typed(context.build(flow_w), str(questions.open_batch(flow_w)["stage"]),
                                   lambda card, reading: (questions.FOLLOWUP, ""))
mine_w = [r for r in er.active_rulings(epic.read_rulings(repo_w, gid_w))
          if r.get("issue") == 2 and r.get("question_id") == "q2"]
h.test_result("second typed words replace the first and stand after go_ahead with no option",
              [r.get("answer_text") for r in mine_w] == ["no, reclaimed only"] and mine_w[0].get("free_text") is True
              and mine_w[0].get("supersedes") == first_w.get("id"), "%s %s" % (first_w, mine_w))

wood_x5 = {"id": "wood", "label": "Wood", "consequence": ""}
h.test_result("only a ruling with a chosen option that agrees may answer a question outright",
              not em._may_apply("architecture", _answered_row("f", 3, "q", "b", answer="", options=False), wood_x5)
              and em._may_apply("architecture", _answered_row("f", 3, "q", "b"), wood_x5)
              and not em._may_apply("architecture", _answered_row("f", 3, "q", "b", answer="brick"), wood_x5)
              and em._may_apply("architecture", {"id": "R1", "source": "stated", "answer_text": "wood"}, wood_x5), "")

# A row that is JSON but not a ruling is skipped, named, and its id is never handed out again.
proj_b, repo_b, gid_b = _fresh_epic("malformed-row", (1,), outside=False)
ledger_b = er._rulings_path(repo_b, gid_b)
ledger_b.parent.mkdir(parents=True, exist_ok=True)
ledger_b.write_text(json.dumps({"id": "R1", "source": "stated", "answer_text": "one"}) + "\n"
                    + json.dumps({"id": "X9", "source": "stated", "answer_text": "bad id"}) + "\n"
                    + json.dumps({"id": "R3", "source": "guess", "answer_text": "bad source"}) + "\n")
err_b = io.StringIO()
with contextlib.redirect_stderr(err_b):
    rows_b = epic.read_rulings(repo_b, gid_b)
    new_b = epic.add_ruling(repo_b, gid_b, {"source": "stated", "answer_text": "four"})
h.test_result("malformed ledger rows are skipped and named by line",
              [r.get("id") for r in rows_b] == ["R1"] and "malformed row on line 2" in err_b.getvalue()
              and "malformed row on line 3" in err_b.getvalue(), err_b.getvalue())
h.test_result("a new ruling does not reuse a malformed row's id", new_b == "R4", str(new_b))

# The sweep's mark never waits on a batch someone else is writing.
repo_k, gid_k, doc_k = _parked_pair("mark-lock")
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

h.summarize_and_exit()
