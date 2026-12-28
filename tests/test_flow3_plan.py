#!/usr/bin/env python3
"""Tests for scripts/flow3/steps/plan.py. No real model is called: the fake claude binary answers."""

import _test_harness  # noqa: F401  (isolates direct runs)

import copy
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
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import comments as issue_comments  # noqa: E402
from scripts.flow3 import voice, context, heal, questions, repoconfig, runner, schemas  # noqa: E402
from scripts.flow3.provider import IssueComment  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.followup_match import Marker, finding_key, render_marker  # noqa: E402
from scripts.flow3.steps import plan, plan_beyond, worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


_COUNTER = [200]


def make_ctx(trust="normal", confirm=False, stances=False, signoff=True):
    """A sandbox repo with principles, a local-provider issue, a flow, and a ready worktree. `signoff` False files
    follow-ups without asking (questions.file_signoff), for tests about the filing itself."""
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    text = ("provider: local\ncheck: {full: 'true'}\nquestions: {trust: %s, confirm_plan: %s%s%s}\n"
            % (trust, "true" if confirm else "false", ", panel_stances: true" if stances else "",
               "" if signoff else ", file_signoff: false"))
    seeded_repo(TMP, origin, clone, {
        ".claude/flow.yaml": text, "README.md": "hi\n",
        "docs/principles.md":
            "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\nSpirit: One place to fix.\n"
            "Revisit if: The helper does not fit.\n",
        "docs/adr/0001.md": "NICK-SAYS-ADR keep one helper\n"})
    # trust and confirm_plan only count from the outside file
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(text)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Plan ticket\n\n\nAdd a thing to src/mod.py.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Plan ticket", clone)
    ctx = context.build(flow)
    worktree.run(ctx)
    return ctx


def script(calls, default=None):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    doc = {"calls": calls}
    if default is not None:
        doc["default"] = default
    SCRIPT.write_text(json.dumps(doc))


def invocations(role=None):
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


NICK = "North Star Nick"
CARL = "Contrarian Carl"
PICKED = ["Rachel", "Tara TypeSafe", "Uncle Bob"]
LENSES = ("adrs", "docs")  # a local-provider repo runs no in-flight lens (that one needs a github provider)


def scout_ok(lens, related=None):
    """A scripted north_star_scout reply that reads its source and finds the given related items."""
    return {"role": "north_star_scout", "label": lens,
            "output": {"sources_read": ["docs/principles.md"], "unreadable": [], "related": related or []}}


def scouts_ok():
    """Nick's three scouts, one per lens. The adrs lens finds one item, so a test can see it reach Nick's prompt."""
    rel = [{"id": "ADR-1", "where": "docs/adr/0001.md:1", "says": "NICK-SAYS-ADR keep one helper", "touches": "src/mod.py"}]
    return [scout_ok(lens, rel if lens == "adrs" else None) for lens in LENSES]


def router(names=None):
    return {"role": "plan_selector", "output": {"stakes": {"summary": "IMPACT-SUMMARY a small change.", "level": "low"},
                                               "experts": [{"name": n, "why": "WHY-" + n} for n in (names if names is not None else PICKED)]}}


def experts(names=None):
    """The isolated experts, then Nick's three scouts. The scouts go last so exps[0] is still an expert."""
    return [{"role": "plan_expert", "label": n, "output": {"advice": ["ADVICE-" + n]}}
            for n in (names or [NICK] + PICKED)] + scouts_ok()


def good_plan():
    return {
        "goal": "Add the thing",
        "non_goals": [],
        "acceptance_criteria": [{"id": "c1", "text": "The thing works"}, {"id": "c2", "text": "The thing is tested"}],
        "units": [
            {"id": "u1", "title": "Core", "files": ["src/mod.py"], "steps": ["write it"], "acceptance": ["c1"]},
            {"id": "u2", "title": "Tests", "files": ["tests/test_mod.py"], "steps": ["test it"],
             "acceptance": ["c2"], "after": ["u1"]},
        ],
        "interfaces": [],
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_mod.py", "home": "tests/test_mod.py"}],
    }


def synth_done(plan_doc=None):
    return {"role": "plan_synthesis", "output": {"status": "done", "plan": plan_doc or good_plan()}}


def synth_asks(*qs):
    return {"role": "plan_synthesis", "output": {"status": "needs_answers", "questions": list(qs)}}


AUDIT_PASS = {"role": "plan_auditor", "output": {"verdict": "pass"}}


def q(qid, kind="architecture", rec="a", **extra):
    doc = {"id": qid, "question": "Question %s?" % qid, "context": "While planning src/mod.py the step hit %s." % qid,
           "options": [{"id": "a", "label": "Option A", "consequence": "A changes the module"},
                       {"id": "b", "label": "Option B", "consequence": "B adds a file"}],
           "recommended": rec, "kind": kind, "reversible": True, "themes": ["reuse"]}
    doc.update(extra)
    return doc


def verdict(qid, outcome="none"):
    return {"role": "resolver", "label": qid, "output": {"results": [
        {"question_id": qid, "outcome": outcome, "principle_id": "", "option_id": "", "reason": "n/a"}]}}


def stop_of(ctx):
    try:
        plan.run(ctx)
    except FlowStop as exc:
        return exc
    return None


h = Harness("Flow v3 plan stage")

# ---- validate_plan: each rule passes and fails -------------------------------------------------
ok = good_plan()
h.test_result("validate_plan: a good plan has no errors", plan.validate_plan(ok) == [], repr(plan.validate_plan(ok)))


def broken(mutate):
    p = copy.deepcopy(good_plan())
    mutate(p)
    return plan.validate_plan(p)


def has(errors, text):
    return any(text in e for e in errors)


e = broken(lambda p: p["units"].append(dict(p["units"][0], title="again")))
h.test_result("validate_plan: duplicate unit ids", has(e, "more than once"), repr(e))
e = broken(lambda p: p["units"][0].update(files=[" "]))
h.test_result("validate_plan: a unit with no files", has(e, "names no files"), repr(e))
e = broken(lambda p: p["units"][1].update(after=["u9"]))
h.test_result("validate_plan: after names a missing unit", has(e, "does not exist"), repr(e))
e = broken(lambda p: p["units"][1].update(after=["u2"]))
h.test_result("validate_plan: a unit after itself", has(e, "after itself"), repr(e))
e = broken(lambda p: p["units"][0].update(after=["u2"]))
h.test_result("validate_plan: a cycle", has(e, "cycle"), repr(e))
e = broken(lambda p: p["units"][0].update(acceptance=["c1", "c9"]))
h.test_result("validate_plan: an unknown acceptance criterion", has(e, "c9"), repr(e))
e = broken(lambda p: p["units"][1].update(files=["src/mod.py"], after=[]))
h.test_result("validate_plan: shared files with no order", has(e, "neither is after the other"), repr(e))
e = broken(lambda p: p["units"][1].update(files=["src/mod.py"]))
h.test_result("validate_plan: shared files are fine when ordered", e == [], repr(e))
p3 = good_plan()
p3["units"].append({"id": "u3", "title": "More", "files": ["src/mod.py"], "steps": ["s"], "acceptance": ["c1"], "after": ["u2"]})
h.test_result("validate_plan: shared files ordered transitively are fine", plan.validate_plan(p3) == [], repr(plan.validate_plan(p3)))
e = broken(lambda p: p["units"][1].update(acceptance=["c1"]))
h.test_result("validate_plan: a criterion no unit lists", has(e, "c2") and has(e, "not listed"), repr(e))
e = broken(lambda p: p.update(test_spec=[]))
h.test_result("validate_plan: no test_spec and no reason", has(e, "untestable_reason"), repr(e))
# r0-29: a missing existing-test file is told to name an existing file, not given the note and format advice.
e = plan.entry_errors({"units": [], "existing_test_edits": [{"file": "tests/x.py", "why": "w"}]}, ["tests/a.py"])
h.test_result("entry_errors: a missing existing-test file is told to name an existing file or remove the entry",
              has(e, "matches no file") and has(e, "name a test file that already exists, or remove the entry")
              and not has(e, "with no note"), repr(e))
e = plan.entry_errors({"units": [], "existing_test_edits": [{"file": "tests/a.py, b.py", "why": "w"}]}, ["tests/a.py"])
h.test_result("entry_errors: a shape error on an existing-test file keeps the one-path-per-entry advice",
              has(e, "with no note") and not has(e, "name a test file that already exists"), repr(e))
e = broken(lambda p: p.update(test_spec=[], untestable_reason="pure documentation"))
h.test_result("validate_plan: an untestable reason excuses an empty test_spec", e == [], repr(e))

# ---- test_spec home: schema, stored plans, the owner-suite rule ------------------------------------------
_syn_schema = schemas.BY_ROLE["plan_synthesis"]
no_home = good_plan()
del no_home["test_spec"][0]["home"]
h.test_result("schema: a plan whose spec tests name a home validates",
              schemas.validate({"status": "done", "plan": good_plan()}, _syn_schema) == [])
h.test_result("schema: a model's plan without a spec test home fails",
              any("home" in x for x in schemas.validate({"status": "done", "plan": no_home}, _syn_schema)))
h.test_result("a stored plan without home still validates and renders, its home shown as unknown",
              plan.validate_plan(no_home) == [] and plan.home_errors(no_home) == []
              and "(tests/test_mod.py, home unknown)" in dict(plan._render_plan(no_home))["Test spec"])
h.test_result("the rendered test spec shows home beside test_file",
              "(tests/test_mod.py, home tests/test_mod.py)" in dict(plan._render_plan(good_plan()))["Test spec"])
_home_cases = [  # (test_file, home, problem expected)
    ("tests/test_x_new.py", "tests/test_flow3_plan.py", False),
    ("tests/test_x_new.py", "tests/test_flow3_spec_tests.py", False),  # an owner whose name holds "spec"
    ("tests/test_x_new.py", "tests/test_flow3_plan_rebuttal.py", False),  # a behaviour-area topic file
    ("pkg/tests/unit/test_x.py", "pkg/tests/test_pkg.py", False),
    ("tests/test_x_new.py", "tests/test_flow3_plan_spec.py", True),
    ("tests/test_x_new.py", "tests/test_flow3_plan_spec_blind.py", True),
    ("tests/test_x_new.py", "tests/test_spec_blind_plan.py", True),
    ("tests/test_x_new.py", "tests/test_flow3_review_fixes.py", True),
    ("tests/test_x_new.py", "tests/test_flow3_770_followups.py", True),
    ("tests/test_x_new.py", "tests/test_1079_home.py", True),
    ("tests/test_x_new.py", "src/test_mod.py", True),  # outside the tests root
]
_home_wrong = []
for _tf, _home, _bad in _home_cases:
    _p = good_plan()
    _p["test_spec"][0].update(test_file=_tf, home=_home)
    if bool(plan.home_errors(_p)) != _bad:
        _home_wrong.append((_home, plan.home_errors(_p)))
h.test_result("home_errors: pass- or issue-named homes and homes outside the tests root are caught, owners pass",
              _home_wrong == [], repr(_home_wrong))

# ---- seating -----------------------------------------------------------------------------------
ctx = make_ctx()
script([router(["Rachel"])] + scouts_ok() + [synth_done(), AUDIT_PASS], default={"output": {"advice": ["x"]}})
plan.run(ctx)
chosen = ctx.flow.data("plan")["chosen"]
seats = ctx.flow.data("plan")["seating"]["seats"]
h.test_result("Nick is always seated, and a thin selector answer is topped up to three domain experts, Carl last",
              chosen[0] == NICK and chosen[-1] == CARL and len(chosen) == 5 and len(set(chosen)) == 5, repr(chosen))
h.test_result("the seating says who chose each seat",
              [x["by"] for x in seats] == ["driver", "selector", "driver", "driver", "driver"]
              and seats[1]["why"] == "WHY-Rachel" and "floor" in seats[2]["why"], repr(seats))

ctx = make_ctx()
many = ["Rachel", "Tara TypeSafe", "Sam System", "Mozart", "Ariadne", "Uncle Bob", "Security Sage", NICK]
script([router(many)] + scouts_ok() + [synth_done(), AUDIT_PASS], default={"output": {"advice": ["x"]}})
plan.run(ctx)
chosen = ctx.flow.data("plan")["chosen"]
h.test_result("the selector may seat seven domain experts; Nick is first, Carl is last and outside the count",
              len(chosen) == 9 and chosen[0] == NICK and chosen[-1] == CARL
              and len(invocations("plan_expert")) == 8 and len(invocations("plan_carl")) == 1, repr(chosen))

ctx = make_ctx()
script([router(["Nobody Real", "Data Scientist Dana"])] + scouts_ok() + [synth_done(), AUDIT_PASS],
       default={"output": {"advice": ["x"]}})
plan.run(ctx)
chosen = ctx.flow.data("plan")["chosen"]
h.test_result("unknown and named-only experts are ignored; the floor is still met",
              len(chosen) == 5 and "Data Scientist Dana" not in chosen and NICK in chosen, repr(chosen))

# ---- happy path: isolation, record, re-entry ---------------------------------------------------------
ctx = make_ctx()
script([router()] + experts() + [synth_done(), AUDIT_PASS])
res = plan.run(ctx)
d = ctx.flow.data("plan")
h.test_result("happy path: done, with data.plan.plan", res.kind == "done" and d["plan"] == good_plan()
              and d["phase"] == "done", repr(res))
h.test_result("happy path: a step record and a journal line",
              len(list((ctx.flow.path / "steps").glob("*-plan.md"))) == 1
              and "Plan written" in (ctx.flow.path / "journal.md").read_text())
record_text = next((ctx.flow.path / "steps").glob("*-plan.md")).read_text()
h.test_result("the record shows the units, the advice and the audit",
              "u1" in record_text and "ADVICE-Rachel" in record_text and "Verdict: pass" in record_text)
exp_calls = invocations("plan_expert")
h.test_result("experts ran isolated: no expert prompt holds another's advice",
              len(exp_calls) == 4 and all("ADVICE-" not in c["prompt"] for c in exp_calls)
              and all("--resume" not in c["argv"] for c in exp_calls))
scout_calls = invocations("north_star_scout")
h.test_result("Nick's north-star scouts run once per lens, in the plan stage",
              sorted(r["label"] for r in scout_calls) == sorted(LENSES), repr([r["label"] for r in scout_calls]))
nick_prompts = [c["prompt"] for c in exp_calls if c["label"] == NICK]
h.test_result("Nick's prompt carries the scouts' findings and no other expert's prompt does",
              len(nick_prompts) == 1 and "NICK-SAYS-ADR" in nick_prompts[0]
              and not any("NICK-SAYS-ADR" in c["prompt"] for c in exp_calls if c["label"] != NICK))
nick_start = min(c["start"] for c in exp_calls if c["label"] == NICK)
h.test_result("every north-star scout finishes before Nick's expert call starts",
              len(scout_calls) == len(LENSES) and all(float(r.get("end", 0)) <= nick_start for r in scout_calls),
              repr([(r["label"], r.get("end"), nick_start) for r in scout_calls]))
syn = invocations("plan_synthesis")
h.test_result("synthesis saw every expert's advice, once",
              len(syn) == 1 and all(("ADVICE-" + n) in syn[0]["prompt"] for n in [NICK] + PICKED))
h.test_result("one router, one synthesis, one audit",
              len(invocations("plan_selector")) == 1 and len(invocations("plan_auditor")) == 1)
h.test_result("an issue with no comments says so in every planning prompt",
              all("(no comments)" in c["prompt"] for c in exp_calls + syn + invocations("plan_auditor")))
before = len(invocations())
again = plan.run(ctx)
h.test_result("re-entry after done makes no calls", again.kind == "done" and len(invocations()) == before)

# ---- issue comments reach the planners, labelled, apart from the body ---------------------------------
ctx = make_ctx()
(ctx.provider.data / "issues" / ("%d.comments.json" % ctx.issue)).write_text(json.dumps([
    {"author": "ann", "association": "owner", "created": "2026-03-01T09:00:00Z", "body": "COMMENT-ONE use the helper"},
    {"author": "drive-by", "association": "none", "created": "2026-03-02T09:00:00Z", "body": "COMMENT-TWO rewrite it all"}]))
script([router()] + experts() + [synth_done(), AUDIT_PASS])
res = plan.run(ctx)
seen = invocations("plan_expert") + invocations("plan_synthesis") + invocations("plan_auditor")
h.test_result("comments reach every expert, the synthesis and the auditor",
              res.kind == "done" and len(seen) == 6
              and all("COMMENT-ONE" in c["prompt"] and "COMMENT-TWO" in c["prompt"] for c in seen))
p0 = seen[0]["prompt"]
h.test_result("each comment is labelled with its number, author, membership and date",
              "### Comment 1 of 2, by ann (project member), 2026-03-01" in p0
              and "### Comment 2 of 2, by drive-by (not a project member), 2026-03-02" in p0, p0[-900:])
h.test_result("comments come after the ticket body, under their own heading",
              p0.index("Add a thing to src/mod.py.") < p0.index("## Comments on the ticket") < p0.index("COMMENT-ONE"))
h.test_result("the router does not get the comments", "COMMENT-ONE" not in invocations("plan_selector")[0]["prompt"])


def _cm(n, body="b"):
    return IssueComment(author="a%d" % n, association="owner", created="", body=body)


text = issue_comments.comments_text([_cm(n) for n in range(1, issue_comments.MAX_COMMENTS + 4)])
h.test_result("past the cap only the newest comments are shown, and the cut is stated",
              "(3 older comments from project members are not shown)" in text and "by a3 " not in text
              and "### Comment 1 of %d, by a4 (project member), date unknown" % issue_comments.MAX_COMMENTS in text,
              text[:300])
text = issue_comments.comments_text([_cm(1, "x" * (issue_comments.MAX_COMMENT_CHARS + 50))])
h.test_result("a long comment is cut and says so",
              "(comment cut here; it is longer)" in text and "x" * (issue_comments.MAX_COMMENT_CHARS + 1) not in text)

# Re-entry after the experts finished but the synthesis crashed does not repeat the experts.
ctx = make_ctx()
script([router()] + experts() + [{"role": "plan_synthesis", "mode": "api_error", "status": 404}])
exc = stop_of(ctx)
h.test_result("a synthesis failure stops", exc is not None, repr(exc))
n_exp = len(invocations("plan_expert"))
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
h.test_result("re-entry after a stop repeats no router or expert call",
              res.kind == "done" and n_exp == 4 and invocations("plan_expert") == [] and invocations("plan_selector") == [])

# ---- auto-answered questions resume the synthesis session ------------------------------------------
ctx = make_ctx()
script([router()] + experts() + [
    synth_asks(q("f1", "fact")),
    {"role": "fact_scout", "label": "f1", "output": {"answers": [
        {"question_id": "f1", "found": True, "option_id": "b", "answer": "B", "quote": "provider: local", "evidence": ".claude/flow.yaml line 1", "source": "repo"}]}},
    synth_done(), AUDIT_PASS])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("an auto-answered fact does not park and resumes the synthesis session",
              res.kind == "done" and len(syn) == 2 and "--resume" in syn[1]["argv"] and "--resume" not in syn[0]["argv"]
              and questions.open_batch(ctx.flow) is None)
h.test_result("the resume prompt carries the answer", "Option B" in syn[1]["prompt"] or "provider: local" in syn[1]["prompt"])
h.test_result("the record lists the question and who decided it",
              "f1" in next((ctx.flow.path / "steps").glob("*-plan.md")).read_text())

ctx = make_ctx(trust="low")
script([router()] + experts() + [synth_asks(q("d2", "detail")), verdict("d2")])
res = plan.run(ctx)
batch = questions.open_batch(ctx.flow)
h.test_result("at low trust a detail with no principle parks as a card instead of being assumed",
              res.kind == "needs_human" and batch is not None and [c["id"] for c in batch["cards"]] == ["d2"])

ctx = make_ctx()
script([router()] + experts() + [
    synth_asks(q("d1", "detail")), verdict("d1"), synth_done(), AUDIT_PASS])
res = plan.run(ctx)
h.test_result("an assumed detail does not park", res.kind == "done" and len(invocations("plan_synthesis")) == 2
              and questions.open_batch(ctx.flow) is None)


# ---- the impact sentence reaches the card ------------------------------------------------------------
ictx = make_ctx()
script([router()] + experts() + [synth_asks(q("i1", "architecture", impact="IMPACT-TEXT users keep their saved filters")),
                                  verdict("i1")])
ires = plan.run(ictx)
ibatch = questions.open_batch(ictx.flow) or {}
icard = next(iter(ibatch.get("cards") or []), {})
h.test_result("a plan question's impact sentence is on its card and in the markdown",
              ires.kind == "needs_human" and icard.get("impact") == "IMPACT-TEXT users keep their saved filters"
              and "**Why it matters:** IMPACT-TEXT" in (ictx.flow.path / "questions.md").read_text(), repr(icard)[:400])
# Every plan prompt that writes questions asks for `impact`, Carl's included (he writes questions in the experts' format).
for _name in ("plan_expert.md", "plan_carl.md", "plan_synthesis.md"):
    _text = (ROOT / "prompts" / "flow3" / _name).read_text()
    h.test_result("%s asks for a question's impact in business terms" % _name,
                  "`impact`" in _text and "gains or risks" in _text)

# ---- a human question parks, then resumes without redoing experts -----------------------------------
ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("h1", "architecture")), verdict("h1")])
res = plan.run(ctx)
batch = questions.open_batch(ctx.flow)
h.test_result("a human-kind question parks with an open batch",
              res.kind == "needs_human" and batch is not None and [c["id"] for c in batch["cards"]] == ["h1"])
n_all = len(invocations())
res = plan.run(ctx)
h.test_result("re-entering while the card is open parks again and calls nothing",
              res.kind == "needs_human" and len(invocations()) == n_all)
questions.apply_reply(ctx, "h1: b")
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("after the reply the plan finishes without re-running experts or the router",
              res.kind == "done" and invocations("plan_expert") == [] and invocations("plan_selector") == []
              and len(syn) == 1 and "--resume" in syn[0]["argv"])
h.test_result("the human's answer reached the synthesis", "Option B" in syn[0]["prompt"] or "Chosen option: b" in syn[0]["prompt"])
h.test_result("the batch was consumed", questions.open_batch(ctx.flow) is None)

# ---- a draft plan written beside the questions is kept when every answer is the recommended one ------
def synth_asks_with_draft(*qs):
    return {"role": "plan_synthesis", "output": {"status": "needs_answers", "questions": list(qs),
                                                 "plan": good_plan()}}


ctx = make_ctx()
script([router()] + experts() + [synth_asks_with_draft(q("h1", "architecture")), verdict("h1")])
res = plan.run(ctx)
questions.apply_reply(ctx, "h1: a")
script([AUDIT_PASS])
res = plan.run(ctx)
h.test_result("a recommended answer keeps the draft: the synthesis is not called a second time",
              res.kind == "done" and invocations("plan_synthesis") == []
              and ctx.flow.data("plan").get("draft_kept") is True, str(ctx.flow.data("plan").keys()))
h.test_result("the kept draft is the plan of record", (ctx.flow.data("plan").get("plan") or {}).get("goal") == "Add the thing")

ctx = make_ctx()
script([router()] + experts() + [synth_asks_with_draft(q("h1", "architecture")), verdict("h1")])
plan.run(ctx)
questions.apply_reply(ctx, "h1: b")
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("an answer other than the recommended one resumes the synthesis with the answer",
              res.kind == "done" and len(syn) == 1 and "--resume" in syn[0]["argv"]
              and not ctx.flow.data("plan").get("draft_kept"))

ctx = make_ctx()
script([router()] + experts() + [synth_asks_with_draft(q("h1", "architecture")), verdict("h1")])
plan.run(ctx)
voice.say(ctx.flow, "Keep the old module name as an alias.", source="say")
questions.apply_reply(ctx, "h1: a")
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
h.test_result("words the human added after the draft was written are never dropped: the synthesis is resumed",
              res.kind == "done" and len(invocations("plan_synthesis")) == 1
              and not ctx.flow.data("plan").get("draft_kept"),
              "%s %s" % (res.kind, len(invocations("plan_synthesis"))))

ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("h1", "architecture")), verdict("h1")])
plan.run(ctx)
questions.apply_reply(ctx, "h1: a")
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
h.test_result("with no draft beside the questions the synthesis is resumed as before",
              res.kind == "done" and len(invocations("plan_synthesis")) == 1)

# ---- audit gaps go back to synthesis exactly once ---------------------------------------------------------
ctx = make_ctx()
script([router()] + experts() + [
    synth_done(),
    {"role": "plan_auditor", "output": {"verdict": "gaps", "gaps": [{"text": "No rollback step", "kind": "plan_gap"}]}},
    synth_done(), AUDIT_PASS])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("audit gaps go back to synthesis once, and the audit does not run again",
              res.kind == "done" and len(syn) == 2 and "--resume" in syn[1]["argv"]
              and "No rollback step" in syn[1]["prompt"] and len(invocations("plan_auditor")) == 1)
h.test_result("the record notes the audit gap", "No rollback step" in next((ctx.flow.path / "steps").glob("*-plan.md")).read_text())

# An unasked-question gap with its card is resolved, and the answer goes back to the synthesis.
ctx = make_ctx()
script([router()] + experts() + [
    synth_done(),
    {"role": "plan_auditor", "output": {"verdict": "gaps", "gaps": [{"text": "Nobody chose A or B", "kind": "unasked_question"}],
                                        "questions": [q("g1", "detail")]}},
    verdict("g1"), synth_done(), AUDIT_PASS])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("an audit question is resolved and its answer goes back to synthesis",
              res.kind == "done" and len(syn) == 2 and "g1" in syn[1]["prompt"])

# The auditor is shown the experts' questions (not their advice) so a silently settled one is caught.
ctx = make_ctx()
exps = experts()
exps[0]["output"]["questions"] = [dict(q("x1", "behaviour"), question="RAISED-BY-EXPERT?")]
script([router()] + exps + [synth_done(), AUDIT_PASS])
res = plan.run(ctx)
aud = invocations("plan_auditor")
h.test_result("the auditor sees the experts' questions but not their advice",
              res.kind == "done" and len(aud) == 1 and "RAISED-BY-EXPERT?" in aud[0]["prompt"]
              and "ADVICE-" not in aud[0]["prompt"])

# ---- an invalid plan is sent back once, then stops ----------------------------------------------------------
bad = good_plan()
bad["acceptance_criteria"].append({"id": "c3", "text": "Never covered"})
ctx = make_ctx()
script([router()] + experts() + [synth_done(bad), AUDIT_PASS, synth_done()])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("an invalid plan is sent back once and then passes",
              res.kind == "done" and len(syn) == 2 and "c3" in syn[1]["prompt"] and "--resume" in syn[1]["argv"])

ctx = make_ctx()
script([router()] + experts() + [synth_done(bad), AUDIT_PASS, synth_done(bad)])
exc = stop_of(ctx)
h.test_result("a plan still invalid after one revision stops (runner)",
              exc is not None and exc.cls == "runner" and "c3" in exc.reason and len(invocations("plan_synthesis")) == 2, repr(exc))
h.test_result("the invalid plan is not recorded as done", ctx.flow.data("plan").get("phase") != "done")

# A pass-named home is sent back once; still bad after that, the plan is kept with a warning, not a stop.
pass_home = good_plan()
pass_home["test_spec"][0]["home"] = "tests/test_mod_spec_blind.py"
ctx = make_ctx()
script([router()] + experts() + [synth_done(pass_home), AUDIT_PASS, synth_done(pass_home)])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
d = ctx.flow.data("plan")
h.test_result("a pass-named home is sent back once, then kept with a recorded warning, not a stop",
              res.kind == "done" and len(syn) == 2 and "test_mod_spec_blind.py" in syn[1]["prompt"]
              and len(d.get("home_warnings") or []) == 1 and "test_mod_spec_blind.py" in d["home_warnings"][0]
              and "test_mod_spec_blind.py" in next((ctx.flow.path / "steps").glob("*-plan.md")).read_text(),
              repr((res, len(syn), d.get("home_warnings"))))

# ---- synthesis protocol errors ------------------------------------------------------------------------------
ctx = make_ctx()
script([router()] + experts() + [{"role": "plan_synthesis", "output": {"status": "needs_answers"}}])
exc = stop_of(ctx)
h.test_result("needs_answers with no questions is a runner stop", exc is not None and exc.cls == "runner", repr(exc))

ctx = make_ctx()
script([router()] + experts() + [{"role": "plan_synthesis", "output": {"status": "done"}}])
exc = stop_of(ctx)
h.test_result("done with no plan is a runner stop", exc is not None and exc.cls == "runner", repr(exc))

# ---- unasked_question gaps without cards: synthesis done vs needs_answers -------------------------
# When auditor returns unasked_question gap with no cards, and synthesis returns done (not needs_answers),
# the plan stage returns needs_human and the plan is not accepted.
ctx = make_ctx()
script([router()] + experts() + [
    synth_done(),
    {"role": "plan_auditor", "output": {"verdict": "gaps", "gaps": [{"text": "Need to decide between X and Y", "kind": "unasked_question"}]}},
    synth_done(), AUDIT_PASS])
res = plan.run(ctx)
h.test_result("unasked_question gap without cards, synthesis done: returns needs_human",
              res.kind == "needs_human")
plan_data = ctx.flow.data("plan")
h.test_result("the plan is not accepted (phase is not done)",
              plan_data.get("phase") != "done")

# When auditor returns unasked_question gap with no cards, but synthesis returns needs_answers with question,
# the normal question path works (doesn't crash, processes the questions).
ctx = make_ctx()
q_unasked = q("uq1", "architecture", rec="a")
script([router()] + experts() + [
    synth_done(),
    {"role": "plan_auditor", "output": {"verdict": "gaps", "gaps": [{"text": "Need to decide between X and Y", "kind": "unasked_question"}]}},
    synth_asks(q_unasked)])
res = plan.run(ctx)
# When synthesis returns needs_answers with questions, the step should return needs_human (waiting for answers)
# not needs_human from the unasked_question path (which only happens if status != needs_answers).
h.test_result("unasked_question gap without cards, synthesis needs_answers with question: parks for question",
              res.kind == "needs_human")
batch = questions.open_batch(ctx.flow)
h.test_result("the question is in an open batch",
              batch is not None and len(batch.get("cards") or []) > 0 and batch["cards"][0].get("id") == "uq1")

# ---- settled rendering: "Decisions made for you" section -----------------------------------------------
# A plan with settled renders the section correctly.
plan_with_settled = good_plan()
plan_with_settled["settled"] = [
    {"question": "Should we use X or Y?", "chosen": "X", "basis": "simplicity", "evidence": "RFC-123"},
    {"question": "Should we add Z?", "chosen": "yes", "basis": "principle", "evidence": "P-reuse"}
]
decided = "\n".join(plan._decided_lines({"syn": {"plan": plan_with_settled}}))
h.test_result("settled items are listed as decided without the human",
              "Should we use X or Y? Decided: X (simplicity: RFC-123)" in decided and "Should we add Z?" in decided, decided)
h.test_result("the plan sections themselves no longer carry the settled list",
              "Decisions made for you" not in dict(plan._render_plan(plan_with_settled)))
for bad in ("not a list", ["not a dict", 123, None]):
    p_bad = good_plan()
    p_bad["settled"] = bad
    h.test_result("malformed settled (%s) does not crash and lists nothing" % type(bad).__name__,
                  plan._decided_lines({"syn": {"plan": p_bad}}) == [])
p_inc = good_plan()
p_inc["settled"] = [{"chosen": "X", "basis": "simplicity"}, {"question": "Valid one", "chosen": "Y", "basis": "test"}]
lines = plan._decided_lines({"syn": {"plan": p_inc}})
h.test_result("settled items without a question are skipped", len(lines) == 1 and "Valid one" in lines[0], repr(lines))

# ---- _raised_text: render "?" for missing label or consequence ----------
# Options with missing label or consequence render as "?".
test_advice = {
    "rachel": {
        "advice": ["advice1"],
        "questions": [
            q("opt1", "behaviour", rec="a"),  # normal question with label and consequence
            {
                "id": "opt2", "question": "About features?", "kind": "architecture",
                "options": [
                    {"id": "a", "consequence": "Consequence A"},  # missing label
                    {"id": "b", "label": "Option B"}  # missing consequence
                ],
                "recommended": "a"
            }
        ]
    }
}
d_test = {
    "chosen": ["rachel"],
    "advice": test_advice
}
raised = plan._raised_text(d_test)
h.test_result("_raised_text renders '?' for missing label",
              "? (Consequence A)" in raised)
h.test_result("_raised_text renders '?' for missing consequence",
              "Option B (?)" in raised)

# ---- the panel: stakes, seating, Carl after the others ------------------------------------------------
ctx = make_ctx()
script([router()] + experts() + [{"role": "plan_carl", "output": {"advice": ["ADVICE-CARL the others are too sure"]}},
                                 synth_done(), AUDIT_PASS])
res = plan.run(ctx)
carl = invocations("plan_carl")
rows = [r["role"] for r in invocations()]
h.test_result("Carl is called once, after every isolated expert and before the synthesis",
              res.kind == "done" and len(carl) == 1
              and max(i for i, r in enumerate(rows) if r == "plan_expert") < rows.index("plan_carl") < rows.index("plan_synthesis"),
              repr(rows))
h.test_result("Carl reads every other expert's advice",
              all(("ADVICE-" + n) in carl[0]["prompt"] for n in [NICK] + PICKED))
h.test_result("the synthesis reads Carl's advice too",
              "ADVICE-CARL" in invocations("plan_synthesis")[0]["prompt"])
rec = next((ctx.flow.path / "steps").glob("*-plan.md")).read_text()
h.test_result("the record states the stakes and why each expert was seated",
              "What is at stake, and who advised" in rec and "IMPACT-SUMMARY" in rec and "WHY-Rachel" in rec
              and "Contrarian Carl (seated by rule)" in rec, rec[:1500])
h.test_result("the record always has the Decided and Worth-a-look lists, even when empty",
              "Decisions made for you" in rec and "Worth a look" in rec and "Found beyond the ticket" in rec)
h.test_result("with confirm_plan false a plan with no questions does not stop", ctx.flow.data("plan").get("waiting") is None)

# ---- a plan with no questions still stops and asks whether to continue --------------------------------
ctx = make_ctx(confirm=True)
script([router()] + experts() + [synth_done(), AUDIT_PASS])
res = plan.run(ctx)
batch = questions.open_batch(ctx.flow) or {}
cards = batch.get("cards") or []
md = (ctx.flow.path / "questions.md").read_text() if (ctx.flow.path / "questions.md").exists() else ""
h.test_result("a plan that needed no answer stops once with the confirm card",
              res.kind == "needs_human" and [c["id"] for c in cards] == ["plan-confirm"]
              and [o["id"] for o in cards[0]["options"]] == ["continue", "revise"], repr((res, cards)))
h.test_result("the confirm stop shows who advised, what was decided without the human, and what is worth a look",
              "## Who advised, and why" in md and "IMPACT-SUMMARY" in md and "## Decided without you" in md
              and "## Worth a look" in md and md.index("## Who advised") < md.index("plan-confirm"), md[:1200])
h.test_result("no step record is written before the human confirms",
              list((ctx.flow.path / "steps").glob("*-plan.md")) == [])
questions.apply_reply(ctx, "plan-confirm: continue")
script([])
res = plan.run(ctx)
h.test_result("answering continue finishes the plan with no further model call",
              res.kind == "done" and invocations() == [] and ctx.flow.data("plan").get("confirmed") is True, repr(res))

ctx = make_ctx(confirm=True)
script([router()] + experts() + [synth_done(), AUDIT_PASS])
plan.run(ctx)
script([{"role": "voice", "output": {"answers": [{"question_id": "plan-confirm", "option_id": "revise",
                                                  "answer": "Change something first", "confidence": "high",
                                                  "reason_quote": "REVISE-WORDS rename the unit"}],
                                    "directions": [], "unplaced": []}}])
questions.apply_reply(ctx, "Change it: REVISE-WORDS rename the unit")
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
batch = questions.open_batch(ctx.flow) or {}
h.test_result("asking for a change resumes the synthesis with the human's words, then asks to confirm again",
              res.kind == "needs_human" and len(syn) == 1 and "REVISE-WORDS" in syn[0]["prompt"]
              and "--resume" in syn[0]["argv"] and [c["id"] for c in batch.get("cards") or []] == ["plan-confirm"],
              repr((res, len(syn))))
questions.apply_reply(ctx, "plan-confirm: continue")
script([])
h.test_result("continue after the revision finishes the plan", plan.run(ctx).kind == "done")

ctx = make_ctx(confirm=True)
script([router()] + experts() + [synth_asks_with_draft(q("h1", "architecture")), verdict("h1")])
plan.run(ctx)
questions.apply_reply(ctx, "h1: a")
script([AUDIT_PASS])
res = plan.run(ctx)
h.test_result("a plan the human already answered a card for is not stopped a second time to confirm",
              res.kind == "done" and questions.open_batch(ctx.flow) is None, repr(res))

# ---- findings beyond the ticket: a sibling is fixed, a recommended fix is a card, the rest is filed or left (#1066)
AUTO_FILE = {"id": "f1", "finding": "FILE-FINDING the importer leaks a handle.", "where": "src/imp.py",
             "same_bug_sibling": False, "recommended": "file_it", "reason": "REASON-F1",
             "issue_title": "TITLE-F1 importer leaks a handle", "issue_body": "BODY-F1"}
AUTO_LEAVE = {"id": "l1", "finding": "LEAVE-FINDING a log line is noisy.", "same_bug_sibling": False,
              "recommended": "leave_it", "reason": "REASON-L1"}


def synth_beyond():
    doc = good_plan()
    doc["settled"] = [{"question": "Name of the helper?", "chosen": "keep it", "basis": "detail", "ids": ["rachel-q1"],
                       "raised_by": ["Rachel"], "disagreement": "DISAGREE Tara wanted a rename"}]
    doc["worth_a_look"] = [{"item": "WORTH-ITEM the cache is never cleared", "raised_by": ["Tara TypeSafe"], "why": "it grows"}]
    return {"role": "plan_synthesis", "output": {"status": "done", "plan": doc, "beyond_ticket": [
        {"id": "b1", "finding": "WIDER-FINDING the exporter drops rows.", "where": "src/export.py",
         "raised_by": ["Rachel"], "same_bug_sibling": False, "recommended": "fix_here", "reason": "REASON-B1 unrelated code",
         "fix_cost": "COST-B1 two more files", "leave_risk": "RISK-B1 exports stay short",
         "issue_title": "TITLE-B1 exporter drops rows", "issue_body": "BODY-B1 details"},
        AUTO_FILE, AUTO_LEAVE,
        {"id": "s1", "finding": "SIBLING-FINDING the same slip in src/mod2.py.", "where": "src/mod2.py",
         "raised_by": ["Tara TypeSafe"], "same_bug_sibling": True, "recommended": "fix_here"}]}}

def expert_with_questions():
    out = experts()
    out[1]["output"]["questions"] = [q("rachel-q1", "detail"), q("rachel-q2", "behaviour")]
    return out

ctx = make_ctx(signoff=False)
script([router()] + expert_with_questions() + [synth_beyond()])
res = plan.run(ctx)
batch = questions.open_batch(ctx.flow) or {}
cards = batch.get("cards") or []
md = (ctx.flow.path / "questions.md").read_text()
h.test_result("a finding wider than the ticket becomes a card with fix here, file it, leave it; the sibling does not",
              res.kind == "needs_human" and [c["id"] for c in cards] == ["beyond-b1"]
              and [o["id"] for o in cards[0]["options"]] == ["fix", "file_start", "file_blocked", "file_it", "leave"]
              and cards[0]["recommended"] == "fix", repr(cards)[:600])
data = ctx.flow.data("plan")
f1 = (data.get("filed") or {}).get("f1") or {}
f1_body = (ctx.provider.data / "issues" / ("%s.md" % f1.get("issue"))).read_text() if f1.get("issue") else ""
h.test_result("a finding recommended file it is filed with the follow-up marker and its key, with no card",
              "TITLE-F1" in f1_body and "BODY-F1" in f1_body and "flow3-followup" in f1_body and f1.get("key")
              and data["beyond_out"]["f1"] == {"choice": "file_it", "auto": True, "reason": "REASON-F1"}, repr(data.get("filed")))
h.test_result("a finding recommended leave it is recorded as left, with no card",
              data["beyond_out"]["l1"] == {"choice": "leave", "auto": True, "reason": "REASON-L1"}, repr(data.get("beyond_out")))
h.test_result("the card carries the finding, each option's cost or risk, and the reason for the recommendation",
              all(t in md for t in ("WIDER-FINDING", "COST-B1", "RISK-B1", "TITLE-B1", "REASON-B1")), md)
h.test_result("the card says who backs the recommendation and who is against it",
              "Backing the recommendation: Plan synthesis. Against it: nobody." in md, md)
h.test_result("the sibling fix and the settled disagreement are listed as decided without the human",
              "SIBLING-FINDING" in md and "DISAGREE Tara wanted a rename" in md
              and md.index("## Decided without you") < md.index("SIBLING-FINDING") < md.index("# The questions"), md)
h.test_result("an expert question the synthesis neither asked nor settled is shown as unaccounted for",
              "WORTH-ITEM" in md and "rachel-q2" in md and "does not say what was done with it" in md
              and "rachel-q1)" not in md, md)
questions.apply_reply(ctx, "beyond-b1: file_it")
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
data = ctx.flow.data("plan")
filed = (data.get("filed") or {}).get("b1") or {}
issue_file = ctx.provider.data / "issues" / ("%s.md" % filed.get("issue"))
rec = next((ctx.flow.path / "steps").glob("*-plan.md")).read_text()
h.test_result("choosing file it makes the driver file the issue, and the draft plan is kept",
              res.kind == "done" and isinstance(filed.get("issue"), int) and issue_file.exists()
              and "TITLE-B1" in issue_file.read_text() and "BODY-B1" in issue_file.read_text()
              and len(invocations("plan_synthesis")) == 1, repr((res, filed)))
h.test_result("the record lists every outcome: the human's filing, the filing and the leave not asked",
              ("you chose to file it: filed as #%s" % filed.get("issue")) in rec and "WIDER-FINDING" in rec
              and ("FILE-FINDING the importer leaks a handle. -> filed as #%s (recommended, not asked)" % f1.get("issue")) in rec
              and "LEAVE-FINDING a log line is noisy. -> left (recommended, not asked)" in rec, rec[-1500:])
n_issues = len(list((ctx.provider.data / "issues").glob("*.md")))
for bid in ("b1", "f1"):
    data["beyond_out"].pop(bid)  # a resume after the filing, before the outcome was saved
plan_beyond.auto_decide(ctx, data, lambda dd: None)
plan_beyond.file_followup(ctx, data, "b1", data["beyond"]["b1"], lambda dd: None, "again")
h.test_result("a follow-up already filed is not filed a second time",
              len(list((ctx.provider.data / "issues").glob("*.md"))) == n_issues)

# A plan with only file and leave findings asks nothing about them; one that matches an open follow-up files nothing.
ctx = make_ctx(confirm=True)
key = finding_key("src/imp.py", "TITLE-F1 importer leaks a handle")
tracked = ctx.provider.create_issue("Old wording", "x\n\n" + render_marker(Marker(key, "other", None, "", ())))
only_auto = synth_beyond()
only_auto["output"]["beyond_ticket"] = [AUTO_FILE, AUTO_LEAVE]
script([router()] + experts() + [only_auto, AUDIT_PASS])
n_issues = len(list((ctx.provider.data / "issues").glob("*.md")))
res = plan.run(ctx)
cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
data = ctx.flow.data("plan")
h.test_result("only file and leave findings raise no card of their own; the plan goes straight to the confirm",
              res.kind == "needs_human" and [c["id"] for c in cards] == ["plan-confirm"], repr((res, cards))[:600])
h.test_result("a finding that exactly matches an open follow-up issue files nothing and is already tracked",
              data["filed"]["f1"].get("matched") and data["filed"]["f1"]["issue"] == tracked
              and len(list((ctx.provider.data / "issues").glob("*.md"))) == n_issues
              and plan_beyond.outcome_text(data, "f1") == "already tracked as #%s" % tracked, repr(data.get("filed")))

ctx = make_ctx()
script([router()] + experts() + [synth_beyond()])
plan.run(ctx)
questions.apply_reply(ctx, "beyond-b1: fix")
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("choosing fix here sends the answer back to the synthesis, and nothing is filed for it",
              res.kind == "done" and len(syn) == 1 and "beyond-b1" in syn[0]["prompt"]
              and "b1" not in ctx.flow.data("plan").get("filed"), repr((res, len(syn))))

def read_words(plan_text, option="", **extra):
    """The reader's scripted call for a typed answer."""
    return {"role": "free_text_reader", "output": dict(
        {"option_id": option, "instruction": plan_text, "clear": True, "heard": plan_text, "plan_instead": plan_text,
         "pivot": "", "directions": []}, **extra)}


# #1290: the beyond-ticket card can start or block the filed issue
from scripts.flow3 import tickets as _tickets  # noqa: E402
from scripts.flow3 import signoff as _signoff  # noqa: E402

# by default a finding the planner would file waits for a yes; one the human answered to file is filed at once
ctx = make_ctx()
_before = len(list((ctx.provider.data / "issues").glob("*.md")))
script([router()] + experts() + [synth_beyond()])
plan.run(ctx)
questions.apply_reply(ctx, "beyond-b1: file_it")
script([synth_done(), AUDIT_PASS])
plan.run(ctx)
_items = _signoff.open_items(ctx.flow)
_filed = [p.read_text() for p in (ctx.provider.data / "issues").glob("*.md")]
h.test_result("by default only the issue the human chose is filed; the planner's own is listed for a yes",
              len(_filed) == _before + 1 and any("TITLE-B1" in t for t in _filed)
              and [r for r in _tickets.load(ctx.repo) if r["issue"] != ctx.issue] == []
              and [i["status"] for i in _items] == ["pending"] and "TITLE-F1" in str(_items[0]), repr(_items)[:500])

for _opt, _queued, _needs in (("file_start", True, []), ("file_blocked", True, "me"), ("file_it", False, [])):
    ctx = make_ctx()
    script([router()] + experts() + [synth_beyond()])
    plan.run(ctx)
    questions.apply_reply(ctx, "beyond-b1: %s" % _opt)
    script([synth_done(), AUDIT_PASS])
    plan.run(ctx)
    _n = ctx.flow.data("plan")["filed"]["b1"]["issue"]
    _row = next((r for r in _tickets.load(ctx.repo) if r["issue"] == _n), None)
    _want = [ctx.issue] if _needs == "me" else _needs
    h.test_result("%s on a plan card %s" % (_opt, "queues the issue in Tower" if _queued else "queues nothing"),
                  (_row is not None) == _queued and (_row is None or list(_row.get("requires") or []) == _want),
                  repr((_n, _row)))
    if _row is not None:
        _tickets.remove(ctx.repo, _n) if hasattr(_tickets, "remove") else None

_d = {"issue": 7, "live": True, "files": ["src/export.py", "lib"]}
for _where, _say in (("src/export.py:12", "Warning: this plan also changes src/export.py"),
                     ("src", "Warning: this plan also changes src/export.py"),
                     ("lib/x.py", "Warning: this plan also changes lib"),
                     ("the exporter module", "Could not check for file overlap"), ("docs/a.md", "")):
    _q = plan_beyond._question("b1", {"where": _where, "finding": "F", "recommended": "file_start", "shown": _d})
    _c = next(o["consequence"] for o in _q["options"] if o["id"] == "file_start")
    h.test_result("start now on %r says: %s" % (_where, _say or "nothing about overlap"),
                  (_say in _c) if _say else ("overlap" not in _c and "conflict" not in _c), _c)
    h.test_result("a warned start now on %r is not recommended" % _where,
                  (_q["recommended"] == "file_start") != _say.startswith("Warning"), _q["recommended"])

# #1232: typed words on a beyond-ticket card file nothing; the follow-up asks first
ctx = make_ctx()
script([router()] + experts() + [synth_beyond()])
plan.run(ctx)
n_issues = len(list((ctx.provider.data / "issues").glob("*.md")))
script([read_words("Fix only the exporter half here.")])
questions.apply_reply(ctx, "beyond-b1: file it, but fix the exporter half here")
res = plan.run(ctx)
cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
h.test_result("typed words on a beyond-ticket card file nothing, decide nothing and raise the follow-up",
              res.kind == "needs_human" and [c["id"] for c in cards] == ["beyond-b1-words-1"]
              and [o["id"] for o in cards[0]["options"]] == ["go_ahead", "fix", "file_start", "file_blocked", "file_it", "leave"]
              and len(list((ctx.provider.data / "issues").glob("*.md"))) == n_issues
              and "b1" not in ctx.flow.data("plan")["beyond_out"]
              and [r["role"] for r in invocations()] == ["reply_triage", "free_text_reader"], repr((res, cards))[:600])
questions.apply_reply(ctx, "beyond-b1-words-1: go_ahead")
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("go_ahead sends the words and the agreed plan to the synthesis, and still files nothing",
              res.kind == "done" and len(syn) == 1 and "file it, but fix the exporter half here" in syn[0]["prompt"]
              and "Fix only the exporter half here." in syn[0]["prompt"]
              and len(list((ctx.provider.data / "issues").glob("*.md"))) == n_issues, repr((res, len(syn))))

# #1232: typed words never keep a draft plan
ctx = make_ctx()
script([router()] + experts() + [synth_asks_with_draft(q("h1", "architecture")), verdict("h1")])
plan.run(ctx)
script([read_words("Use A, but behind a flag.")])
questions.apply_reply(ctx, "h1: sure, but behind a flag")
res = plan.run(ctx)
cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
h.test_result("typed words beside a draft plan keep nothing and raise the follow-up",
              res.kind == "needs_human" and [c["id"] for c in cards] == ["h1-words-1"]
              and not ctx.flow.data("plan").get("draft_kept"), repr((res, cards))[:400])
questions.apply_reply(ctx, "h1-words-1: go_ahead")
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("go_ahead there resumes the synthesis with the words instead of keeping the draft",
              res.kind == "done" and len(syn) == 1 and "sure, but behind a flag" in syn[0]["prompt"]
              and not ctx.flow.data("plan").get("draft_kept"), repr((res, len(syn))))

# A finding the human answered is not asked again when the resumed synthesis re-lists it with the same id.
def synth_relist():
    out = synth_beyond()
    lst = out["output"]["beyond_ticket"]
    lst[0] = dict(lst[0], finding="WIDER-FINDING reworded on the re-list", reason="The human chose leave it")
    lst.append({"id": "b2", "finding": "NEW-FINDING a second, different problem.", "where": "src/other.py",
                "raised_by": ["Rachel"], "same_bug_sibling": False, "recommended": "fix_here", "reason": "REASON-B2",
                "fix_cost": "COST-B2", "leave_risk": "RISK-B2"})
    return out

ctx = make_ctx()
script([router()] + experts() + [synth_beyond()])
plan.run(ctx)
questions.apply_reply(ctx, "beyond-b1: leave")
script([synth_relist(), AUDIT_PASS])
res = plan.run(ctx)
data = ctx.flow.data("plan")
cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
h.test_result("a finding answered in round 1 and re-listed with the same id is not asked again; a new one is",
              res.kind == "needs_human" and [c["id"] for c in cards] == ["beyond-b2"]
              and sorted(data["beyond"]) == ["b1", "b2", "f1", "l1", "s1"], repr((res, cards))[:600])
h.test_result("the re-listed finding keeps its recorded answer and its original text",
              data["beyond_out"]["b1"]["choice"] == "leave" and "reworded" not in data["beyond"]["b1"]["finding"],
              repr(data.get("beyond_out")))

# #848: the re-list hands back the card id, once or twice wrapped in "beyond-"; it is the same finding.
def synth_relist_card_id(prefix: str):
    out = synth_beyond()
    lst = out["output"]["beyond_ticket"]
    lst[0] = dict(lst[0], id=prefix + "b1", finding="WIDER-FINDING reworded under the card id")
    return out

for prefix in ("beyond-", "beyond-beyond-"):
    ctx = make_ctx()
    script([router()] + experts() + [synth_beyond()])
    plan.run(ctx)
    questions.apply_reply(ctx, "beyond-b1: leave")
    script([synth_relist_card_id(prefix), AUDIT_PASS])
    res = plan.run(ctx)
    data = ctx.flow.data("plan")
    cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
    h.test_result("#848: an answered finding re-listed as %r is not asked again" % (prefix + "b1"),
                  res.kind == "done" and not [c for c in cards if "b1" in str(c.get("id"))]
                  and sorted(data["beyond"]) == ["b1", "f1", "l1", "s1"] and data["beyond_out"]["b1"]["choice"] == "leave",
                  repr((res, [c.get("id") for c in cards], sorted(data.get("beyond") or {})))[:600])

ctx = make_ctx(trust="normal")
script([router()] + experts() + [synth_asks_with_draft(q("d1", "detail", must_ask=True)), AUDIT_PASS])
res = plan.run(ctx)
h.test_result("a model cannot force a card with must_ask: the driver strips it and the detail is settled as before",
              res.kind == "done", repr(res))

# ---- #1217: a recorded answer reaches the next revise; answered ids are reused; the cap stop can be resumed ----
def bad_plan():
    doc = good_plan()
    doc["units"][1]["acceptance"] = ["c1"]  # c2 is listed by no unit: the driver's validation fails
    return doc


ctx = make_ctx()
script([router()] + experts() + [
    {"role": "plan_synthesis", "output": {"status": "needs_answers", "questions": [q("h1", "architecture")],
                                          "plan": bad_plan()}}, verdict("h1")])
plan.run(ctx)
questions.apply_reply(ctx, "h1: a")
script([AUDIT_PASS, synth_done()])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("#1217: an answer kept with the draft reaches the next validation revise's New answers section",
              res.kind == "done" and len(syn) == 1 and "mechanical validation" in syn[0]["prompt"]
              and "Question h1" in syn[0]["prompt"] and "Chosen option: a" in syn[0]["prompt"]
              and "(no new answers)" not in syn[0]["prompt"]
              and not ctx.flow.data("plan").get("unsent_answers"),
              repr((res, [c["prompt"][-700:] for c in syn])))

_rounds = plan.MAX_QUESTION_ROUNDS
try:
    plan.MAX_QUESTION_ROUNDS = 1  # one round used: a repeat counted as a round would stop at the cap
    ctx = make_ctx()
    script([router()] + experts() + [synth_asks(q("h1", "architecture")), verdict("h1")])
    plan.run(ctx)
    questions.apply_reply(ctx, "h1: b")
    script([synth_asks(q("h1", "architecture")), synth_done(), AUDIT_PASS])
    exc = stop_of(ctx)
    d = ctx.flow.data("plan")
    syn = invocations("plan_synthesis")
    h.test_result("#1217: a synthesis question whose id is already answered is not asked again and adds no round",
                  exc is None and d.get("phase") == "done" and d["q_rounds"] == 1 and questions.open_batch(ctx.flow) is None
                  and len(syn) == 2 and "Question h1 (already answered earlier" in syn[1]["prompt"]
                  and "Chosen option: b" in syn[1]["prompt"], repr((exc, d.get("q_rounds"), len(syn))))

    ctx = make_ctx()
    script([router()] + experts() + [synth_asks(q("h1", "architecture")), verdict("h1")])
    plan.run(ctx)
    questions.apply_reply(ctx, "h1: b")
    script([synth_asks(q("h1", "architecture")), synth_asks_with_draft(q("h1", "architecture")), AUDIT_PASS])
    exc = stop_of(ctx)
    d = ctx.flow.data("plan")
    h.test_result("#1217: asked again after the earlier answer was re-sent, the plan written beside it is used",
                  exc is None and d.get("phase") == "done" and len(invocations("plan_synthesis")) == 2
                  and d["q_rounds"] == 1, repr((exc, d.get("phase"))))

    ctx = make_ctx()
    script([router()] + experts() + [synth_asks(q("h1", "architecture")), verdict("h1")])
    plan.run(ctx)
    questions.apply_reply(ctx, "h1: b")
    script([synth_asks(q("h1", "architecture")), synth_asks(q("h1", "architecture"))])
    exc = stop_of(ctx)
    h.test_result("#1217: a synthesis that keeps repeating an answered question with no plan stops, saying resume helps",
                  exc is not None and exc.cls == "runner" and "already answered" in exc.reason
                  and "plain resume" in exc.reason, repr(exc))
    script([synth_done(), AUDIT_PASS])
    exc = stop_of(ctx)
    syn = invocations("plan_synthesis")
    h.test_result("#1217: a plain resume after that stop re-sends the earlier answer and the plan goes on",
                  exc is None and ctx.flow.data("plan").get("phase") == "done" and len(syn) == 1
                  and "Question h1 (already answered earlier" in syn[0]["prompt"], repr((exc, len(syn))))

    ctx = make_ctx()
    script([router()] + experts() + [synth_asks(q("h1", "architecture")), verdict("h1")])
    plan.run(ctx)
    questions.apply_reply(ctx, "h1: b")
    script([synth_asks(q("h2", "architecture"))])
    exc = stop_of(ctx)
    h.test_result("#1217: a new question past the round cap stops, and the stop says a plain resume asks it",
                  exc is not None and "question rounds" in exc.reason and "plain resume" in exc.reason, repr(exc))
    script([verdict("h2")])
    exc = stop_of(ctx)
    cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
    h.test_result("#1217: resuming the round-cap stop asks the question as one more round, with no hand edit",
                  exc is None and [c["id"] for c in cards] == ["h2"] and ctx.flow.data("plan")["q_rounds"] == 2,
                  repr((exc, [c.get("id") for c in cards])))
    questions.apply_reply(ctx, "h2: b")
    script([synth_done(), AUDIT_PASS])
    exc = stop_of(ctx)
    h.test_result("#1217: once answered, the extra round's answer goes to the synthesis and the plan finishes",
                  exc is None and ctx.flow.data("plan").get("phase") == "done"
                  and "Question h2" in invocations("plan_synthesis")[0]["prompt"], repr(exc))
finally:
    plan.MAX_QUESTION_ROUNDS = _rounds

# The queued answer survives a restart: the validation revise after a kept draft fails, a fresh run resumes.
ctx = make_ctx()
script([router()] + experts() + [
    {"role": "plan_synthesis", "output": {"status": "needs_answers", "questions": [q("h1", "architecture")],
                                          "plan": bad_plan()}}, verdict("h1")])
plan.run(ctx)
questions.apply_reply(ctx, "h1: a")
script([AUDIT_PASS, {"role": "plan_synthesis", "mode": "api_error", "status": 404}])
exc = stop_of(ctx)
h.test_result("#1217: a failed validation revise stops and keeps the queued answer",
              exc is not None and ctx.flow.data("plan").get("unsent_answers"), repr(exc))
bad_home = good_plan()
bad_home["test_spec"][0]["home"] = "elsewhere/test_mod.py"
script([synth_done(bad_home), synth_done()])
res = plan.run(ctx)
syn = invocations("plan_synthesis")
h.test_result("#1217: after a restart the queued answer reaches the next revise, and only that one",
              res.kind == "done" and len(syn) == 2 and "mechanical validation" in syn[0]["prompt"]
              and "Question h1" in syn[0]["prompt"] and "Question h1" not in syn[1]["prompt"]
              and not ctx.flow.data("plan").get("unsent_answers"),
              repr((res, [c["prompt"][-500:] for c in syn])))

# A resume carrying a repeat's earlier answer that fails leaves it unsent: a restart sends it again.
ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("h1", "architecture")), verdict("h1")])
plan.run(ctx)
questions.apply_reply(ctx, "h1: b")
script([synth_asks(q("h1", "architecture")), {"role": "plan_synthesis", "mode": "api_error", "status": 404}])
exc = stop_of(ctx)
d = ctx.flow.data("plan")
h.test_result("#1217: a failed resume of a repeat stops without marking the answer as re-sent",
              exc is not None and not d.get("reused_sent") and not d.get("reused_pending"), repr((exc, d.get("reused_sent"))))
script([synth_done(), AUDIT_PASS])
exc = stop_of(ctx)
syn = invocations("plan_synthesis")
h.test_result("#1217: after that restart the earlier answer is sent again and the plan goes on",
              exc is None and ctx.flow.data("plan").get("phase") == "done" and len(syn) == 1
              and "Question h1 (already answered earlier" in syn[0]["prompt"] and "Chosen option: b" in syn[0]["prompt"],
              repr((exc, len(syn))))

# An answered id asking something else is a new question: it is carded and counts as a round.
ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("h1", "architecture")), verdict("h1")])
plan.run(ctx)
questions.apply_reply(ctx, "h1: b")
script([synth_asks(q("h1", "architecture", question="A DIFFERENT question under the same id?")), verdict("h1")])
exc = stop_of(ctx)
cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
h.test_result("#1217: a question reusing an answered id with different text is asked as a new card",
              exc is None and [c["id"] for c in cards] == ["h1"]
              and "A DIFFERENT question" in json.dumps(cards) and ctx.flow.data("plan")["q_rounds"] == 2,
              repr((exc, [c.get("id") for c in cards])))

# A confirm revision resets the extra round granted past the cap, with q_rounds.
ctx = make_ctx(confirm=True)
script([router()] + experts() + [synth_done(), AUDIT_PASS])
plan.run(ctx)
d = ctx.flow.data("plan")
d["extra_rounds"] = 1
ctx.flow.set_data("plan", d)
script([{"role": "voice", "output": {"answers": [{"question_id": "plan-confirm", "option_id": "revise",
                                                  "answer": "Change something first", "confidence": "high",
                                                  "reason_quote": "REVISE-WORDS rename the unit"}],
                                    "directions": [], "unplaced": []}}])
questions.apply_reply(ctx, "Change it: REVISE-WORDS rename the unit")
script([synth_done(), AUDIT_PASS])
res = plan.run(ctx)
d = ctx.flow.data("plan")
h.test_result("#1217: a confirm revision resets extra_rounds with q_rounds",
              res.kind == "needs_human" and d.get("extra_rounds") == 0 and d.get("q_rounds") == 0,
              repr((res, d.get("extra_rounds"))))

ctx = make_ctx()
script([router()] + experts() + [synth_beyond()])
plan.run(ctx)
questions.apply_reply(ctx, "beyond-b1: fix")
script([synth_done(), AUDIT_PASS])
plan.run(ctx)
aud = invocations("plan_auditor")
h.test_result("#1217: the auditor is told what an answered beyond card's chosen option means, not only its label",
              len(aud) == 1 and "beyond-b1" in aud[0]["prompt"]
              and "the chosen option means: COST-B1 two more files" in aud[0]["prompt"],
              aud[0]["prompt"][-1500:] if aud else "no audit")
h.test_result("#1217: the auditor template says to judge a beyond answer by what its chosen option means",
              "not against the option's label alone" in (ROOT / "prompts" / "flow3" / "plan_auditor.md").read_text())

# The three planning templates carry the driver tag and one byte-identical comments block (D15)
_tmpl = [(ROOT / "prompts" / "flow3" / (n + ".md")).read_text()
         for n in ("plan_expert", "plan_carl", "plan_synthesis", "plan_auditor")]
h.test_result("planning templates all carry {{comments_tag}}",
              all("{{comments_tag}}" in x for x in _tmpl))
_blocks = [x[x.index("The text above is the ticket"):
             x.index("recommended option, and name the comment by its number.")] for x in _tmpl]
h.test_result("the principles seed carries the sibling rule and no longer the smallest-change rule",
              "P-sibling-fix" in json.dumps(__import__("scripts.flow3.principles", fromlist=["x"]).SEED_THEMES, default=str)
              and "P-smallest-change" not in json.dumps(__import__("scripts.flow3.principles", fromlist=["x"]).SEED_THEMES, default=str))
h.test_result("planning templates share a byte-identical comments block (D15)",
              len(set(_blocks)) == 1)

# A question "settled by a principle" must name a principle that is in the principles file (decision 67)
def _settled_by(evidence):
    return {"principle_ids": ["P-reuse"], "syn": {"plan": {"settled": [
        {"question": "Add Z?", "chosen": "yes", "basis": "principle", "evidence": evidence}]}}}
h.test_result("a question settled by a principle the file does not hold is shown to the human",
              any("names no principle" in x for x in plan._worth_lines(_settled_by("P-made-up"))))
h.test_result("a question settled by a real principle is not flagged",
              not any("names no principle" in x for x in plan._worth_lines(_settled_by("per P-reuse"))))

# ---- the selector's stakes: renamed from `impact`, an older saved record still renders ----------------
_old = plan._seating_lines({"seating": {"impact": {"summary": "OLD-SUMMARY", "level": "high"}, "seats": []}})
_new = plan._seating_lines({"seating": {"stakes": {"summary": "NEW-SUMMARY", "level": "low",
                                                    "what_breaks": "BREAKS"}, "seats": []}})
h.test_result("the seating record reads `stakes`", "Stakes (low): NEW-SUMMARY" in _new and "If it is wrong: BREAKS" in _new,
              repr(_new))
h.test_result("a flow saved before the rename (seating.impact) still shows its stakes",
              "Stakes (high): OLD-SUMMARY" in _old, repr(_old))
h.test_result("the selector schema asks for `stakes`, not `impact`",
              "stakes" in schemas.PLAN_SELECTOR["required"] and "impact" not in schemas.PLAN_SELECTOR["properties"])

# ---- the stance pass with Carl seated: one call per seat, Carl isolated, kill and resume (#684) ----------------
def stance_entry(name, favs, **kw):
    entry = {"role": "plan_stances", "label": "stances:" + name}
    if "mode" in kw:
        entry.update(kw)
    else:
        entry["output"] = {"stances": [{"question_id": qid, "favours": f, "why": "SWHY-%s-%s" % (qid, f), "criticisms": []}
                                       for qid, f in favs.items()]}
    return entry


def stance_verdict(qid):
    return {"role": "resolver", "label": qid, "output": {"results": [
        {"question_id": qid, "outcome": "none", "principle_id": "", "option_id": "", "reason": "n/a"}]}}


CARL_ADVICE = {"role": "plan_carl", "output": {"advice": ["ADVICE-CARL the others are too sure"]}}
SEAT_NAMES = [NICK] + PICKED + [CARL]
qs2 = [q("s1"), q("s2")]

ctx = make_ctx(stances=True)
script([router()] + experts() + [CARL_ADVICE, synth_asks(*qs2)]
       + [stance_entry(n, {"s1": "a", "s2": "a"}) for n in SEAT_NAMES] + [stance_verdict("s1"), stance_verdict("s2")])
res = plan.run(ctx)
chosen = ctx.flow.data("plan")["chosen"]
calls = invocations("plan_stances")
h.test_result("stances with Carl seated: exactly one plan_stances call per seat, Carl's included",
              CARL in chosen and len(calls) == len(chosen) == 5
              and sorted(r["label"].split(":", 1)[1] for r in calls) == sorted(chosen), repr((chosen, [r["label"] for r in calls])))
carl_p = [r["prompt"] for r in calls if r["label"] == "stances:" + CARL]
other_p = [r["prompt"] for r in calls if r["label"] != "stances:" + CARL]
h.test_result("stances with Carl seated: Carl's call is isolated, with every question and no other expert's advice",
              len(carl_p) == 1 and "s1" in carl_p[0] and "s2" in carl_p[0]
              and not any("ADVICE-" + n in carl_p[0] for n in PICKED + [NICK])
              and not any("ADVICE-CARL" in p for p in other_p), "")
views_final = ctx.flow.data("plan")["stances"]["final"]
h.test_result("stances with Carl seated: each question has one view per seat and Carl's stance lands",
              all(sorted(v["expert"] for v in views_final[qid]["views"]) == sorted(chosen) for qid in ("s1", "s2"))
              and any(v["expert"] == CARL and v.get("favours") == "a" for v in views_final["s1"]["views"]),
              repr(views_final.get("s1")))
h.test_result("stances with Carl seated: a stance view of Carl's is marked as a stance, not a panel",
              all(v.get("origin") == "stance" for v in views_final["s1"]["views"]))

# kill after 2 of 5 stance calls returned, then resume: only the remaining calls are made
ctx = make_ctx(stances=True)
os.environ["FLOW3_LIMIT_CEILING_SECS"] = "0"
try:
    script([router()] + experts() + [CARL_ADVICE, synth_asks(*qs2)]
           + [stance_entry(n, {"s1": "a", "s2": "a"}) for n in SEAT_NAMES[:2]]
           + [stance_entry(n, {}, mode="limit", resets_at=4102444800) for n in SEAT_NAMES[2:]])
    try:
        plan.run(ctx)
        killed = None
    except FlowStop as exc:
        killed = exc
    first_calls = [r["label"] for r in invocations("plan_stances")]
finally:
    os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)
h.test_result("kill and resume: a resumable stop stops the stage after the first calls",
              killed is not None and killed.resumable and len(first_calls) == 5, repr((killed, first_calls)))
script([stance_entry(n, {"s1": "a", "s2": "a"}) for n in SEAT_NAMES[2:]] + [stance_verdict("s1"), stance_verdict("s2")])
res = plan.run(ctx)
second_calls = [r["label"] for r in invocations("plan_stances")]
h.test_result("kill and resume: the resume calls only the experts that had not returned, so the total is one per seat",
              res.kind == "needs_human" and sorted(second_calls) == sorted("stances:" + n for n in SEAT_NAMES[2:])
              and len(first_calls) - len(SEAT_NAMES[2:]) + len(second_calls) == len(SEAT_NAMES), repr((res, second_calls)))
h.test_result("kill and resume: every seat ends with a live view on both questions",
              all(len([v for v in ctx.flow.data("plan")["stances"]["final"][qid]["views"] if v.get("stance") != "absent"]) == 5
                  for qid in ("s1", "s2")))

# a second run on the same saved state makes no stance call
script([])
res = plan.run(ctx)
h.test_result("re-run: a second entry on the same questions makes 0 plan_stances calls", not invocations("plan_stances"), repr(res))

heal._sleep, runner._sleep = _REAL_SLEEPS
# The kill-and-resume test above left a shared back-off (a limit that resets in 2100); with the real sleeps
# back, the first scout call below would wait on it. Clear it.
runner._limit_path().unlink(missing_ok=True)

# ---- North Star scouts (scripts/flow3/north_star.py): the plan stage --------------------------------------
# No test here runs gh: the in-flight snapshot script is a stub, and every model call is the fake binary.
from scripts.flow3 import config as ns_config, north_star as ns  # noqa: E402

NS_DIR = TMP / "ns"
NS_DIR.mkdir(exist_ok=True)
NS_STUB = NS_DIR / "in-flight-snapshot.py"
NS_STUB.write_text(r'''import os, sys
here = os.path.dirname(os.path.abspath(__file__))
mode_path = os.path.join(here, "mode")
mode = open(mode_path).read().strip() if os.path.exists(mode_path) else "ok"
args = sys.argv[1:]
def arg(flag):
    return args[args.index(flag) + 1]
if mode == "fail":
    sys.exit(1)
text = "unavailable: rate limited\n" if mode == "partial" else "#7 Open issue about the helper\n"
open(arg("--out"), "w").write(text)
open(arg("--bodies-out"), "w").write("#7 body\n")
''')
ns.IN_FLIGHT_SCRIPT = NS_STUB
_NS_N = [9000]
ADR_TEXT = "Decision: keep one helper for sums.\n"
ADR_REL = [{"id": "ADR-1", "where": "docs/adr/0001.md:1", "says": "keep one helper for sums", "touches": "src/calc.py"}]
DOC_REL = [{"id": "README", "where": "README.md:1", "says": "A small calculator for the team", "touches": ""}]


def ns_mode(mode):
    (NS_DIR / "mode").write_text(mode)


class NsGitHub:
    """Stands in for the github provider: the snapshot runs (against the stub) only for a github provider."""
    name = "github"


def ns_scout(lens, related=None, read=None):
    return {"role": "north_star_scout", "label": lens,
            "output": {"sources_read": read or ["docs/adr/0001.md"], "unreadable": [], "related": related or []}}


def ns_all_ok():
    return [ns_scout("adrs", ADR_REL), ns_scout("docs", DOC_REL, ["README.md"]),
            ns_scout("in-flight", [{"id": "#7", "where": "#7", "says": "helper issue", "touches": ""}],
                     ["in-flight snapshot"])]


def ns_make():
    """A sandbox with an adr in docs/adr, a flow, and a github-like provider for the snapshot."""
    _NS_N[0] += 1
    n = _NS_N[0]
    origin = TMP / ("ns-o%d.git" % n)
    clone = TMP / ("ns-c%d" % n)
    seeded_repo(TMP, origin, clone, {".claude/flow.yaml": "provider: local\ncheck: {full: 'true'}\n",
                                     "README.md": "A small calculator for the team.\n",
                                     "docs/adr/0001.md": ADR_TEXT})
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % n)).write_text("# NS ticket\n\nBody.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), n, "NS ticket", clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    flow.set_data("plan", {"plan": {"goal": "Add the thing."}})
    ctx = context.build(flow)
    ctx.provider = NsGitHub()
    return ctx


def ns_lens_labels():
    return sorted(r["label"] for r in invocations("north_star_scout"))


# T1: a plan stage makes one haiku scout call per lens
ns_mode("ok")
script(ns_all_ok())
ctx = ns_make()
st = ns.ensure(ctx, stage="plan", subject="Add the thing.")
rows = invocations("north_star_scout")
h.test_result("NS T1: plan stage makes exactly one haiku scout call per lens",
              ns_lens_labels() == sorted(ns.LENSES) and len(rows) == 3
              and all(r["model"] == ns_config.MODELS["north_star_scout"] == "haiku" for r in rows),
              str([(r["label"], r["model"]) for r in rows]))
h.test_result("NS T1: every lens is ok after the plan stage",
              all((st["lenses"].get(lens) or {}).get("status") == "ok" for lens in ns.LENSES), str(st["lenses"]))

# T2: one failed scout gives its blind line; the flow continues with the other two
ns_mode("ok")
script([ns_scout("adrs", ADR_REL), {"role": "north_star_scout", "label": "docs", "mode": "empty"},
        {"role": "north_star_scout", "label": "docs", "mode": "empty"},  # the one fresh retry fails too
        ns_scout("in-flight", [{"id": "#7", "where": "#7", "says": "helper issue", "touches": ""}],
                 ["in-flight snapshot"])])
ctx = ns_make()
st = ns.ensure(ctx, stage="plan", subject="Add the thing.")
txt = ns.render(st, stage="plan", snap=ns.Snapshot("", "", "2026-12-09T00:00:00", None))
h.test_result("NS T2: a failed docs scout is blind and the other lenses are still read",
              ns.blind_lenses(st) == [("docs", "call-failed")]
              and (st["lenses"]["adrs"]["status"], st["lenses"]["in-flight"]["status"]) == ("ok", "ok"),
              str(ns.blind_lenses(st)))
h.test_result("NS T2: Nick's prompt material has the NORTH STAR BLIND line for that lens only",
              "NORTH STAR BLIND: docs scout could not be used (call-failed)." in txt
              and "NORTH STAR BLIND: adrs" not in txt and "NORTH STAR BLIND: in-flight" not in txt, txt[:400])

# T3: a resumable stop in a scout still stops the flow; a resume calls only the lens not yet saved
ns_mode("ok")
script([ns_scout("adrs", ADR_REL), {"role": "north_star_scout", "label": "docs", "mode": "limit"},
        ns_scout("in-flight", [{"id": "#7", "where": "#7", "says": "helper issue", "touches": ""}],
                 ["in-flight snapshot"])])
ctx = ns_make()
stopped = None
os.environ["FLOW3_LIMIT_CEILING_SECS"] = "0"  # a limit stops the flow now instead of waiting it out
# The scouts run in parallel. When the docs scout's limit is recorded before a sibling scout starts, that
# sibling would sleep out the shared back-off (about an hour) with the real sleep (#974). Skip the sleep.
_t3_sleep = runner._sleep
runner._sleep = lambda s: None  # type: ignore[assignment]
try:
    ns.ensure(ctx, stage="plan", subject="Add the thing.")
except FlowStop as exc:
    stopped = exc
finally:
    runner._sleep = _t3_sleep  # type: ignore[assignment]
    os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)
    runner._limit_path().unlink(missing_ok=True)  # the resume below must not wait on the recorded back-off
h.test_result("NS T3: a usage-limit stop during a scout still stops the flow", stopped is not None,
              "no FlowStop raised")
saved = (ns.load_state(ctx).get("lenses") or {})
h.test_result("NS T3: the stopped lens is not saved as blind",
              (saved.get("docs") or {}).get("status") != "blind", str(saved.get("docs")))
script([ns_scout("docs", DOC_REL, ["README.md"])])
ns.ensure(ctx, stage="plan", subject="Add the thing.")
h.test_result("NS T3: a resume calls only the docs lens", ns_lens_labels() == ["docs"], str(ns_lens_labels()))

# T4: the adrs scout's folders come from the local yaml, with the fallbacks and rejected paths
ns_mode("ok")
script([ns_scout("docs", DOC_REL, ["README.md"]), ns_scout("in-flight", [], ["in-flight snapshot"]),
        ns_scout("adrs", [], ["docs/adr"])])
ctx = ns_make()
base = ns.merge_base(ctx)
h.test_result("NS T4: with no local yaml the decision folders fall back to docs/adr",
              ns.decision_paths(ctx, base) == (["docs/adr"], []), str(ns.decision_paths(ctx, base)))
(ctx.repo_root / ".claude" / "reviewers").mkdir(parents=True)
yaml_path = ctx.repo_root / ".claude" / "reviewers" / "north-star-nick-local.yaml"
yaml_path.write_text("strategicDocuments:\n  adrDirectory: notes/adr\n  decisionsDirectory: /etc/decisions\n"
                     "  constraintsDirectory: ../up\n")
h.test_result("NS T4: a configured folder that is missing is reported, and absolute or '..' paths are rejected",
              ns.decision_paths(ctx, base) == ([], ["notes/adr"]), str(ns.decision_paths(ctx, base)))
st = ns.ensure(ctx, stage="plan", subject="Add the thing.")
h.test_result("NS T4: a missing configured folder makes the adrs lens blind",
              ns.blind_lenses(st) == [("adrs", "configured-path-missing")], str(ns.blind_lenses(st)))
yaml_path.write_text("strategicDocuments: [unclosed\n")
h.test_result("NS T4: a malformed yaml falls back to the default folders",
              ns.decision_paths(ctx, base) == (["docs/adr"], []), str(ns.decision_paths(ctx, base)))

# T5: nothing related is 'nothing related'; a quote the driver cannot find is blind
ns_mode("ok")
script([ns_scout("adrs", []), ns_scout("docs", [{"id": "README", "where": "README.md:1",
                                                 "says": "a quote that is not in the file", "touches": ""}],
                                       ["README.md"]),
        ns_scout("in-flight", [], ["in-flight snapshot"])])
ctx = ns_make()
st = ns.ensure(ctx, stage="plan", subject="Add the thing.")
txt = ns.render(st, stage="plan", snap=ns.Snapshot("", "", "2026-12-09T00:00:00", None))
h.test_result("NS T5: a scout that read its sources and found nothing is ok, not blind",
              st["lenses"]["adrs"]["status"] == "ok" and "nothing related found" in txt, str(st["lenses"]["adrs"]))
h.test_result("NS T5: a related item whose quote does not verify makes its lens blind",
              st["lenses"]["docs"]["status"] == "blind" and st["lenses"]["docs"]["reason"] == "quotes-unverified",
              str(st["lenses"]["docs"]))

# T-plan-blind: the docs scout fails twice in the plan stage; the flow goes on, Nick is told, the plan lists it
_keep_sleep = heal._sleep
heal._sleep = lambda s: None  # type: ignore[assignment]
ns_mode("ok")
ctx = make_ctx()
script([router()] + [{"role": "plan_expert", "label": n, "output": {"advice": ["ADVICE-" + n]}} for n in [NICK] + PICKED]
       + [scout_ok("adrs"), {"role": "north_star_scout", "label": "docs", "mode": "empty"},
          {"role": "north_star_scout", "label": "docs", "mode": "empty"}]
       + [synth_done(), AUDIT_PASS])
res = plan.run(ctx)
heal._sleep = _keep_sleep
nick_p = [c["prompt"] for c in invocations("plan_expert") if c["label"] == NICK]
rec = next((ctx.flow.path / "steps").glob("*-plan.md")).read_text()
h.test_result("NS plan: a failed docs scout gives Nick a BLIND line for docs only, and the flow goes on",
              res.kind == "done" and len(nick_p) == 1 and "NORTH STAR BLIND: docs scout" in nick_p[0]
              and "NORTH STAR BLIND: adrs" not in nick_p[0], repr(res))
h.test_result("NS plan: the plan lists the blind docs scout under Worth a look",
              "North Star Nick's docs scout was blind" in rec, rec[-800:])

h.summarize_and_exit()
