#!/usr/bin/env python3
"""Tests for T11: each flow3 decision row logs `recommended` and `principle_pick`.

Assumed interface (the implementer must conform; this file cannot be edited):

  Writer: `scripts.flow3.questions.resolve(ctx, stage, questions)` (auto answers: assumed / principle / fact)
          and `scripts.flow3.questions.apply_reply(ctx, text)` (human answers) both end in
          `questions._record`, which appends a row to `<FLOW3_HOME>/<repo>/decisions.jsonl` through
          `principles.append_decision(repo, row)`.
  Reader: `scripts.flow3.principles.read_decisions(repo)` returns every row.

  Two new row keys, present on every row that reads back:
    recommended    str | None: the option id the card (or question) recommended; None when it had none
    principle_pick str | None: the option id a principle pointed to (a deciding principle, whether or not it
                   was auto-applied: at trust "low" it is only advice on the card, `card["principle_pick"]`);
                   None when no principle pointed anywhere
  An old row written without either key reads back with both set to None (read_decisions fills them in;
  the on-disk line need not change). A row appended WITH the keys round-trips them unchanged.
  Nothing else about rows changes.

Existing decision-log tests (run these unchanged): tests/test_flow3_principles.py,
tests/test_flow3_questions.py, tests/test_flow3_record.py, tests/test_flow3_epic.py,
tests/test_flow3_cli.py, tests/test_tower_precedents.py.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, principles, questions, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

h = Harness("Flow v3 decision recommendation")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


_COUNTER = [0]


def make_ctx(trust="normal"):
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    text = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: %s}\n" % trust
    (clone / ".claude" / "flow.yaml").write_text(text)
    # trust only counts from the outside file
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(text)
    (clone / "README.md").write_text("hi\n")
    (clone / "docs").mkdir()
    (clone / "docs" / "principles.md").write_text(
        "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\nSpirit: One place to fix.\n"
        "Revisit if: The helper does not fit.\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# T\n\n\nThe first real line of the body.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "T", clone)
    return context.build(flow)


def script(calls):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def q(qid, kind="architecture", rec="a", **extra):
    doc = {"id": qid, "question": "Question %s?" % qid, "context": "While editing src/mod.py the step hit %s." % qid,
           "options": [{"id": "a", "label": "Option A", "consequence": "A changes the module"},
                       {"id": "b", "label": "Option B", "consequence": "B adds a file"}],
           "recommended": rec, "kind": kind, "reversible": True, "themes": ["reuse"]}
    doc.update(extra)
    return doc


def verdict(qid, outcome, pid="", option="", reason="because"):
    return {"results": [{"question_id": qid, "outcome": outcome, "principle_id": pid, "option_id": option,
                         "reason": reason}]}


def row_of(ctx, qid):
    rows = [r for r in principles.read_decisions(ctx.repo) if r.get("id") == qid]
    return rows[-1] if rows else {}


# ---- a decision answered with the recommended option -------------------------------------------

# Assumed (normal trust, a detail no principle decides): the recommendation is taken.
ctx = make_ctx()
script([{"role": "resolver", "label": "d1", "output": verdict("d1", "none")}])
auto, human = questions.resolve(ctx, "plan", [q("d1", "detail", rec="b")])
r = row_of(ctx, "d1")
h.test_result("assumed answer: recommended equals answer", r.get("source") == "assumed" and r.get("answer") == "b"
              and r.get("recommended") == "b" and r.get("recommended") == r.get("answer"), repr(r))
h.test_result("assumed answer: no principle pointed, principle_pick is None",
              "principle_pick" in r and r["principle_pick"] is None, repr(r))

# Human answers the recommended option (fast path reply "id: option").
ctx = make_ctx(trust="low")
script([{"role": "resolver", "label": "h1", "output": verdict("h1", "none")}])
auto, human = questions.resolve(ctx, "plan", [q("h1", "architecture", rec="a")])
questions.apply_reply(ctx, "h1: a")
r = row_of(ctx, "h1")
h.test_result("human takes the recommendation: recommended equals answer",
              r.get("source") == "human" and r.get("answer") == "a" and r.get("recommended") == "a", repr(r))

# ---- an answer that differs from the recommendation --------------------------------------------

ctx = make_ctx(trust="low")
script([{"role": "resolver", "label": "h2", "output": verdict("h2", "none")}])
questions.resolve(ctx, "plan", [q("h2", "architecture", rec="a")])
questions.apply_reply(ctx, "h2: b")
r = row_of(ctx, "h2")
h.test_result("human differs from the recommendation: both are kept apart",
              r.get("answer") == "b" and r.get("recommended") == "a", repr(r))

# ---- the principle pick ------------------------------------------------------------------------

# At low trust a deciding principle is only advice; the human then answers something else.
ctx = make_ctx(trust="low")
script([{"role": "resolver", "label": "p1", "output": verdict("p1", "decides", "P-x", "b", "reuse fits")}])
auto, human = questions.resolve(ctx, "plan", [q("p1", "architecture", rec="a")])
questions.apply_reply(ctx, "p1: a")
r = row_of(ctx, "p1")
h.test_result("principle advice at low trust is logged beside a different human answer",
              r.get("answer") == "a" and r.get("recommended") == "a" and r.get("principle_pick") == "b", repr(r))

# At normal trust a deciding principle answers; its pick is the answer.
ctx = make_ctx(trust="normal")
script([{"role": "resolver", "label": "p2", "output": verdict("p2", "decides", "P-x", "b", "reuse fits")}])
auto, human = questions.resolve(ctx, "plan", [q("p2", "architecture", rec="a")])
r = row_of(ctx, "p2")
h.test_result("principle answer: principle_pick equals answer, recommended is the card's",
              r.get("source") == "principle:P-x" and r.get("answer") == "b" and r.get("principle_pick") == "b"
              and r.get("recommended") == "a", repr(r))

# No principle: principle_pick is None even when a human answers.
ctx = make_ctx(trust="low")
script([{"role": "resolver", "label": "n1", "output": verdict("n1", "none")}])
questions.resolve(ctx, "plan", [q("n1", "architecture", rec="a")])
questions.apply_reply(ctx, "n1: b")
r = row_of(ctx, "n1")
h.test_result("no principle gives principle_pick None", "principle_pick" in r and r["principle_pick"] is None, repr(r))

# ---- a card with no recommendation -------------------------------------------------------------

ctx = make_ctx()
script([{"role": "fact_scout", "label": "f1", "output": {"answers": [
    {"question_id": "f1", "found": True, "option_id": "b", "answer": "B", "quote": "provider: local",
     "evidence": ".claude/flow.yaml line 1", "source": "repo"}]}}])
auto, human = questions.resolve(ctx, "plan", [q("f1", "fact", rec="")])
r = row_of(ctx, "f1")
h.test_result("a question with no recommendation gives recommended None",
              r.get("answer") == "b" and "recommended" in r and r["recommended"] is None, repr(r))

# ---- the log itself: old rows and round trip ---------------------------------------------------

REPO = "t11-repo"
OPTS = [{"id": "a", "label": "Use the helper", "consequence": "c"}, {"id": "b", "label": "Write new", "consequence": "d"}]
old = {"ts": "2026-01-01T00:00:00+00:00", "flow": "1-x", "issue": 1, "stage": "plan", "id": "old1", "question": "Q",
       "kind": "architecture", "themes": ["reuse"], "options": OPTS, "answer": "a", "answer_text": "Use the helper",
       "source": "human", "reason": "", "verbatim": "", "overruled": False}
principles.repo_dir(REPO)  # ensure the state directory exists
(principles.repo_dir(REPO) / "decisions.jsonl").write_text(json.dumps(old) + "\n")
rows = principles.read_decisions(REPO)
h.test_result("a row without the fields loads, with both as None",
              len(rows) == 1 and rows[0]["id"] == "old1" and rows[0]["answer"] == "a"
              and "recommended" in rows[0] and rows[0]["recommended"] is None
              and "principle_pick" in rows[0] and rows[0]["principle_pick"] is None, repr(rows))

principles.append_decision(REPO, dict(old, id="new1", recommended="b", principle_pick="a"))
principles.append_decision(REPO, dict(old, id="new2", recommended=None, principle_pick=None))
rows = {r["id"]: r for r in principles.read_decisions(REPO)}
h.test_result("new fields round-trip through the log, old row alongside unchanged",
              rows["new1"]["recommended"] == "b" and rows["new1"]["principle_pick"] == "a"
              and rows["new2"]["recommended"] is None and rows["new2"]["principle_pick"] is None
              and rows["old1"].get("recommended", "missing") is None and rows["old1"]["answer"] == "a", repr(rows))

h.summarize_and_exit()
