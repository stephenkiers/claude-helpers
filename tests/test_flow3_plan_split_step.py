#!/usr/bin/env python3
"""Tests for scripts/flow3/steps/plan_split_step.py (#944 part 2): the split offer, the card, the filing and the
stop. No real model is called: the fake claude binary answers. The provider is the local one."""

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
TMP = Path(temp_dir(prefix="flow3-split-step-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import config, context, heal, plan_split, questions, repoconfig, runner, schemas  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan, plan_split_step, worktree  # noqa: E402
from scripts.flow3.types import Answer, FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 plan split step")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


_COUNTER = [300]


def make_ctx(split_over=None, confirm=False):
    """A sandbox repo with a local-provider issue, a flow and a ready worktree."""
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    text = ("provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: %s}\n"
            % ("true" if confirm else "false"))
    if split_over is not None:
        text += "plan: {split_over_units: %d}\n" % split_over
    (clone / ".claude" / "flow.yaml").write_text(text)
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
    (issues / ("%d.md" % issue)).write_text("# Big ticket\n\n\nAdd many things.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Big ticket", clone)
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


def big_plan(n=6):
    """A valid plan with n units in a chain: u2 after u1, and so on."""
    units = []
    for i in range(1, n + 1):
        u = {"id": "u%d" % i, "title": "Part %d" % i, "files": ["src/m%d.py" % i], "steps": ["do it"],
             "acceptance": ["c1"]}
        if i > 1:
            u["after"] = ["u%d" % (i - 1)]
        units.append(u)
    return {"goal": "Add many things", "non_goals": [], "acceptance_criteria": [{"id": "c1", "text": "It works"}],
            "units": units, "interfaces": [], "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_m1.py", "home": "tests/test_m1.py"}]}


GOOD_SPLIT = {"tickets": [
    {"title": "Split A", "summary": "The first half.", "units": ["u1", "u2", "u3"], "after": [], "tests": ["t1"]},
    {"title": "Split B", "summary": "The second half.", "units": ["u4", "u5"], "after": [0], "tests": []},
    {"title": "Split C", "summary": "The last part.", "units": ["u6"], "after": [1], "tests": []},
], "why": "Each half ships alone."}
BAD_SPLIT = {"tickets": [{"title": "All", "summary": "", "units": ["u1"], "after": [], "tests": ["t1"]},
                         {"title": "Rest", "summary": "", "units": ["u2"], "after": [], "tests": []}], "why": ""}
READY_OK = {"role": "plan_split_ready", "output": {"gaps": []}}


def split_call(output, label=None):
    e = {"role": "plan_split", "output": output}
    if label:
        e["label"] = label
    return e


def plan_data(n=6):
    return {"syn": {"status": "done", "plan": big_plan(n), "questions": []}, "session": "SYN-SESSION"}


def plan_run_calls():
    """A whole plan stage: the selector, Nick's scouts, a done synthesis of six units, a passing audit, the split."""
    scouts = [{"role": "north_star_scout", "label": lens,
               "output": {"sources_read": ["docs/principles.md"], "unreadable": [], "related": []}}
              for lens in ("adrs", "docs")]
    return ([{"role": "plan_selector", "output": {"stakes": {"summary": "S", "level": "low"},
                                                  "experts": [{"name": n, "why": "w"}
                                                              for n in ("Rachel", "Tara TypeSafe", "Uncle Bob")]}}]
            + scouts + [{"role": "plan_synthesis", "output": {"status": "done", "plan": big_plan(6)}},
                        {"role": "plan_auditor", "output": {"verdict": "pass"}}, split_call(GOOD_SPLIT)])


class Settle:
    """A settle stand-in: None (the card waits) unless answers are given; records what it was asked."""

    def __init__(self, answers=None):
        self.answers = answers
        self.asked = []

    def __call__(self, ctx, d, qs, tag, source_role, session):
        self.asked.append((qs, tag, source_role, session))
        if self.answers is None:
            d["waiting"] = tag
            return None
        return self.answers


def saver(ctx):
    return lambda dd: ctx.flow.set_data("plan", dd)


def human(option_id, text="", reason=""):
    return {plan_split.SPLIT_ID: Answer(question_id=plan_split.SPLIT_ID, option_id=option_id,
                                        text=text or option_id, source="human", reason=reason)}


def stop_of(fn):
    try:
        fn()
    except FlowStop as exc:
        return exc
    return None


def journal(ctx):
    p = ctx.flow.path / "journal.md"
    return p.read_text() if p.exists() else ""


def issue_text(ctx, n):
    return (ctx.provider.data / "issues" / ("%d.md" % n)).read_text()


# ---- registration ----------------------------------------------------------------------------------
h.test_result("plan_split runs on the synthesis model with its own limits",
              config.MODELS.get("plan_split") == config.MODELS["plan_synthesis"] == "opus"
              and config.LIMITS.get("plan_split") == (10, 600), repr(config.LIMITS.get("plan_split")))
h.test_result("schemas.BY_ROLE['plan_split'] is PLAN_SPLIT", schemas.BY_ROLE.get("plan_split") is schemas.PLAN_SPLIT)

# ---- off, or not oversized: no call ------------------------------------------------------------------
for label, split_over, n in (("the limit is 0 (off)", 0, 9), ("the plan is at the limit", 5, 5),
                             ("the plan is under the limit", 5, 2)):
    ctx = make_ctx(split_over)
    script([])
    d = plan_data(n)
    settle = Settle()
    got = plan_split_step.check(ctx, d, settle, saver(ctx))
    h.test_result("check: %s: no call, no card, None" % label,
                  got is None and invocations() == [] and settle.asked == [], repr((got, invocations())))

# ---- oversized, valid proposal: the card, then split files and stops ------------------------------------
ctx = make_ctx()
script([split_call(GOOD_SPLIT)])
d = plan_data(6)
settle = Settle()
got = plan_split_step.check(ctx, d, settle, saver(ctx))
calls = invocations("plan_split")
h.test_result("an oversized plan (default limit 5) asks once for a split, resuming the synthesis session",
              len(calls) == 1 and calls[0]["resume"] == "SYN-SESSION" and "\"u6\"" in calls[0]["prompt"]
              and "has 6 units" in calls[0]["prompt"] and "at most 5" in calls[0]["prompt"], repr(calls))
h.test_result("a valid proposal is saved and the split card waits",
              got is not None and got.kind == "needs_human" and d["split"]["proposal"] == GOOD_SPLIT
              and ctx.flow.data("plan")["split"]["proposal"] == GOOD_SPLIT, repr(got))
q0 = settle.asked[0][0][0] if settle.asked else {}
h.test_result("the card is the split question, tagged split, asked of the synthesis session",
              q0.get("id") == plan_split.SPLIT_ID and q0.get("recommended") == "split" and q0.get("must_ask") is True
              and settle.asked[0][1:] == ("split", "plan_synthesis", "SYN-SESSION"), repr(settle.asked[:1]))
h.test_result("the split card does not count as a plan question (the confirm card still follows on continue)",
              not d.get("human_cards"), repr(d.get("human_cards")))

script([READY_OK])
plan_split_step.take_answer(ctx, d, human("split"), saver(ctx))
stop = stop_of(lambda: plan_split_step.check(ctx, d, Settle(), saver(ctx)))
filed = d["split"].get("filed") or []
nums = [r.get("number") for r in filed]
h.test_result("split: three tickets filed in order and the flow stops as split, naming each",
              stop is not None and stop.cls == "split" and len(nums) == 3 and all(nums)
              and all("#%d" % n in stop.reason for n in nums) and "#%d" % ctx.issue in stop.reason
              and "Tower" in stop.reason, repr((stop, filed)))
ready = invocations()
h.test_result("filing makes exactly one agent call, a fresh readiness check, which passes",
              [r["role"] for r in ready] == ["plan_split_ready"] and not ready[0]["resume"]
              and "not checked" not in stop.reason, repr((ready, stop)))
a, b, c = nums
deps = [ctx.provider.get_issue(n).depends_on for n in nums]
h.test_result("each ticket depends on the tickets in its after", deps == [(), (a,), (b,)], repr(deps))
h.test_result("each ticket's title and body come from ticket_bodies",
              [ctx.provider.get_issue(n).title for n in nums] == ["Split A", "Split B", "Split C"]
              and "Split from #%d." % ctx.issue in issue_text(ctx, a) and "Part 6" in issue_text(ctx, c))
h.test_result("each ticket is linked as a sub-issue of the original",
              ctx.provider.sub_issues(ctx.issue) == nums and all(r.get("linked") for r in filed),
              repr(ctx.provider.sub_issues(ctx.issue)))
h.test_result("the journal lists the filed tickets", all("#%d" % n in journal(ctx) for n in nums))
script([])
before = sorted(p.name for p in (ctx.provider.data / "issues").glob("*.md"))
stop2 = stop_of(lambda: plan_split_step.check(ctx, dict(ctx.flow.data("plan")), Settle(), saver(ctx)))
after = sorted(p.name for p in (ctx.provider.data / "issues").glob("*.md"))
h.test_result("re-entry raises the same stop and files nothing new",
              stop2 is not None and stop2.cls == "split" and stop2.reason == stop.reason and before == after
              and invocations() == [], repr(stop2))

# ---- the same path through plan.run: the split card comes before the confirm card ---------------------
ctx = make_ctx(confirm=True)
script(plan_run_calls(), default={"output": {"advice": ["x"]}})
res = plan.run(ctx)
cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
h.test_result("plan.run: an oversized plan shows the split card first",
              res.kind == "needs_human" and [x["id"] for x in cards] == [plan_split.SPLIT_ID], repr((res, cards)))
questions.apply_reply(ctx, "%s: continue" % plan_split.SPLIT_ID)
script([])
res = plan.run(ctx)
cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
h.test_result("plan.run: continue goes on to the confirm card with no model call",
              res.kind == "needs_human" and [x["id"] for x in cards] == ["plan-confirm"] and invocations() == []
              and ctx.flow.data("plan")["split"]["choice"] == "continue", repr((res, cards)))
questions.apply_reply(ctx, "plan-confirm: continue")
res = plan.run(ctx)
h.test_result("plan.run: after continue the split card is never asked again and the plan finishes",
              res.kind == "done" and invocations() == [], repr(res))

ctx = make_ctx()
script(plan_run_calls(), default={"output": {"advice": ["x"]}})
plan.run(ctx)
questions.apply_reply(ctx, "%s: split" % plan_split.SPLIT_ID)
script([READY_OK])
stop = stop_of(lambda: plan.run(ctx))
h.test_result("plan.run: split files the tickets and stops the flow as split",
              stop is not None and stop.cls == "split" and len(ctx.provider.sub_issues(ctx.issue)) == 3
              and [r["role"] for r in invocations()] == ["plan_split_ready"], repr((stop, invocations())))

# ---- continue: None, never asked again -------------------------------------------------------------
ctx = make_ctx()
script([split_call(GOOD_SPLIT)])
d = plan_data(6)
got = plan_split_step.check(ctx, d, Settle(human("continue", "Continue as one ticket", "keep it together")),
                            saver(ctx))
h.test_result("continue answered at once: check returns None and keeps the human's words",
              got is None and d["split"]["choice"] == "continue" and d["split"].get("words") == "keep it together"
              and "keep it together" in journal(ctx), repr(d["split"]))
script([])
settle = Settle()
got = plan_split_step.check(ctx, d, settle, saver(ctx))
h.test_result("after continue: no call and no card, ever again", got is None and settle.asked == [] and invocations() == [])

# take_answer: a table of answers and the choice each records
for label, ans, want, words in (
        ("split", human("split"), "split", None),
        ("continue", human("continue", "Continue as one ticket"), "continue", None),
        ("no answer", {}, "continue", None)):
    ctx = make_ctx()
    d = plan_data(6)
    plan_split_step.take_answer(ctx, d, ans, saver(ctx))
    h.test_result("take_answer: %s records %s" % (label, want),
                  d["split"]["choice"] == want and d["split"].get("words") == words
                  and ctx.flow.data("plan")["split"]["choice"] == want, repr(d["split"]))

# #1232: words that chose neither option decide nothing; the plan is revised with them instead
ctx = make_ctx()
d = dict(plan_data(6), split={"proposal": GOOD_SPLIT})
revise = plan_split_step.take_answer(ctx, d, human("go_ahead", "do it as one but be careful"), saver(ctx))
h.test_result("take_answer: an agreed plan of the person's own records no choice and asks for a revised plan",
              revise is True and not d["split"].get("choice") and not d["split"].get("proposal"), repr(d["split"]))

def read_words(plan_text, option="", **extra):
    """The reader's scripted call for a typed answer."""
    return {"role": "free_text_reader", "output": dict(
        {"option_id": option, "instruction": plan_text, "clear": True, "heard": plan_text, "plan_instead": plan_text,
         "pivot": "", "directions": []}, **extra)}


ctx = make_ctx()
script(plan_run_calls(), default={"output": {"advice": ["x"]}})
plan.run(ctx)
issues_before = sorted(p.name for p in (ctx.provider.data / "issues").glob("*.md"))
script([read_words("Drop the last two units and keep one ticket.")])
questions.apply_reply(ctx, "%s: yes split it but only the first half" % plan_split.SPLIT_ID)
res = plan.run(ctx)
cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
h.test_result("plan.run: typed words on the split card split and file nothing, and raise the follow-up",
              res.kind == "needs_human" and [x["id"] for x in cards] == [plan_split.SPLIT_ID + "-words-1"]
              and [o["id"] for o in cards[0]["options"]] == ["go_ahead", "split", "continue"]
              and not ctx.flow.data("plan")["split"].get("choice") and ctx.provider.sub_issues(ctx.issue) == []
              and sorted(p.name for p in (ctx.provider.data / "issues").glob("*.md")) == issues_before
              and [r["role"] for r in invocations()] == ["free_text_reader"], repr((res, cards)))
questions.apply_reply(ctx, "%s-words-1: split" % plan_split.SPLIT_ID)
script([READY_OK])
stop = stop_of(lambda: plan.run(ctx))
h.test_result("plan.run: split picked on the follow-up files the tickets like the original card's answer",
              stop is not None and stop.cls == "split" and len(ctx.provider.sub_issues(ctx.issue)) == 3, repr(stop))

ctx = make_ctx()
script(plan_run_calls(), default={"output": {"advice": ["x"]}})
plan.run(ctx)
script([read_words("Drop the last two units and keep one ticket.")])
questions.apply_reply(ctx, "%s: only do the first half" % plan_split.SPLIT_ID)
plan.run(ctx)
questions.apply_reply(ctx, "%s-words-1: go_ahead" % plan_split.SPLIT_ID)
script([{"role": "plan_synthesis", "mode": "api_error", "status": 404}])  # enough to see what it was asked
stop_of(lambda: plan.run(ctx))
syn = invocations("plan_synthesis")
h.test_result("plan.run: go_ahead on the person's own plan splits nothing and revises the plan with their words",
              len(syn) == 1 and "only do the first half" in syn[0]["prompt"]
              and "Drop the last two units and keep one ticket." in syn[0]["prompt"]
              and not ctx.flow.data("plan")["split"].get("choice") and ctx.provider.sub_issues(ctx.issue) == [],
              repr(invocations()))

# ---- an invalid proposal twice: no card, the flow goes on -------------------------------------------
ctx = make_ctx()
script([split_call(BAD_SPLIT, "split"), split_call(BAD_SPLIT, "split-repair")])
d = plan_data(6)
settle = Settle()
got = plan_split_step.check(ctx, d, settle, saver(ctx))
calls = invocations("plan_split")
h.test_result("an invalid proposal gets one repair call carrying the errors",
              len(calls) == 2 and "unit u3 is not in any ticket" in calls[1]["prompt"], repr([c["prompt"][-400:] for c in calls]))
h.test_result("still invalid: no card, choice continue with the reason, a journal line, None",
              got is None and settle.asked == [] and d["split"]["choice"] == "continue"
              and "could not propose a valid split" in d["split"]["why"]
              and "goes on as one ticket" in journal(ctx), repr(d["split"]))

ctx = make_ctx()
script([split_call(BAD_SPLIT, "split"), split_call(GOOD_SPLIT, "split-repair")])
d = plan_data(6)
got = plan_split_step.check(ctx, d, Settle(), saver(ctx))
h.test_result("a repair that fixes the proposal shows the card",
              got is not None and got.kind == "needs_human" and d["split"]["proposal"] == GOOD_SPLIT, repr(got))

ctx = make_ctx()
script([{"role": "plan_split", "mode": "no_output"}, {"role": "plan_split", "mode": "no_output"}],
       default={"role": "plan_split", "mode": "no_output"})
d = plan_data(6)
got = plan_split_step.check(ctx, d, Settle(), saver(ctx))
h.test_result("calls with no usable output: the flow goes on as one ticket",
              got is None and d["split"]["choice"] == "continue" and "no usable output" in d["split"]["why"],
              repr(d.get("split")))

# ---- a filing failure on ticket 2, then a resume ------------------------------------------------------
ctx = make_ctx()
d = plan_data(6)
d["split"] = {"proposal": GOOD_SPLIT, "choice": "split"}
real_create = ctx.provider.create_issue
made = []


def flaky_create(title, body, depends_on=()):
    if title == "Split B" and not made:
        made.append(title)
        raise ProviderError("HTTP 502")
    return real_create(title, body, depends_on=depends_on)


ctx.provider.create_issue = flaky_create  # type: ignore[method-assign]
script([READY_OK])
stop = stop_of(lambda: plan_split_step.check(ctx, d, Settle(), saver(ctx)))
saved = ctx.flow.data("plan")["split"]["filed"]
h.test_result("create fails on ticket 2: an environment stop naming it, with what was filed",
              stop is not None and stop.cls == "environment" and "ticket 2 of 3" in stop.reason
              and "HTTP 502" in stop.reason and len(stop.tried) == 1 and "ticket 1" in stop.tried[0],
              repr(stop))
first = saved[0].get("number")
h.test_result("ticket 1 is recorded and ticket 2 has only its intent", bool(first) and not saved[1].get("number")
              and saved[1]["intent"] == "file", repr(saved))
d2 = dict(ctx.flow.data("plan"))
script([])
stop = stop_of(lambda: plan_split_step.check(ctx, d2, Settle(), saver(ctx)))
filed = d2["split"]["filed"]
titles = [ctx.provider.get_issue(int(p.stem)).title for p in (ctx.provider.data / "issues").glob("*.md")]
h.test_result("resume: ticket 1 is not filed again, tickets 2 and 3 are, and the flow stops as human",
              stop is not None and stop.cls == "split" and filed[0]["number"] == first
              and sorted(titles).count("Split A") == 1 and titles.count("Split B") == 1 and titles.count("Split C") == 1,
              repr((stop, titles)))
h.test_result("resume after a filing failure makes no agent call", invocations() == [], repr(invocations()))
h.test_result("resume: ticket 2 depends on ticket 1", ctx.provider.get_issue(filed[1]["number"]).depends_on == (first,))

# ---- an intent with no number and an open issue of that exact title: reused -----------------------------
ctx = make_ctx()
existing = ctx.provider.create_issue("Split A", "filed before the run ended")
d = plan_data(6)
d["split"] = {"proposal": GOOD_SPLIT, "choice": "split", "filed": [{"intent": "file", "title": "Split A"}]}
script([READY_OK])
stop = stop_of(lambda: plan_split_step.check(ctx, d, Settle(), saver(ctx)))
titles = [ctx.provider.get_issue(int(p.stem)).title for p in (ctx.provider.data / "issues").glob("*.md")]
h.test_result("an interrupted filing is found by its exact title and reused, not filed twice",
              stop is not None and stop.cls == "split" and d["split"]["filed"][0]["number"] == existing
              and titles.count("Split A") == 1 and ctx.provider.sub_issues(ctx.issue)[0] == existing, repr(titles))

# ---- a link failure is recorded and named, not retried ---------------------------------------------------
ctx = make_ctx()
d = plan_data(6)
d["split"] = {"proposal": GOOD_SPLIT, "choice": "split"}
tries = []


def no_link(parent, child):
    tries.append(child)
    raise ProviderError("HTTP 403")


ctx.provider.add_sub_issue = no_link  # type: ignore[method-assign]
script([READY_OK])
stop = stop_of(lambda: plan_split_step.check(ctx, d, Settle(), saver(ctx)))
h.test_result("a link failure: still a human stop, naming the unlinked tickets",
              stop is not None and stop.cls == "split" and "Not linked as sub-issues" in stop.reason
              and "HTTP 403" in stop.reason and len(tries) == 3, repr(stop))
script([])
stop_of(lambda: plan_split_step.check(ctx, d, Settle(), saver(ctx)))
h.test_result("a link failure is not retried on re-entry, and re-entry makes no agent call",
              len(tries) == 3 and invocations() == [], repr((tries, invocations())))

heal._sleep, runner._sleep = _REAL_SLEEPS  # type: ignore[assignment]
h.summarize_and_exit()
