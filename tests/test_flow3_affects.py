#!/usr/bin/env python3
"""
Spec-blind tests for options naming the tickets they affect (#679): schema (S), filter_affects/allowed_issues (F),
cards and rendering (C), resolve journaling (R) and the plan_synthesis prompt (B7, B8). No real model is called:
the fake claude binary answers. Test names carry the plan's test number.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-affects-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, epic_rulings, heal, questions, repoconfig, runner, schemas  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan, review_merge, worktree  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 option affects")
_COUNTER = [1200]


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_ctx(with_worktree: bool = False, issue: int = 0, extra_issues: Dict[int, str] = {}) -> Any:
    _COUNTER[0] += 1
    n = issue or _COUNTER[0]
    origin = TMP / ("o%d.git" % _COUNTER[0])
    clone = TMP / ("c%d" % _COUNTER[0])
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    text = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal}\n"
    (clone / ".claude" / "flow.yaml").write_text(text)
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)  # trust only counts outside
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
    (issues / ("%d.md" % n)).write_text("# Affects ticket\n\n\nAdd a thing to src/mod.py.\n")
    for num, title in extra_issues.items():
        (issues / ("%d.md" % num)).write_text("# %s\n\nbody\n" % title)
    flow = FlowDir.create(repoconfig.repo_name(clone), n, "Affects ticket", clone)
    ctx = context.build(flow)
    if with_worktree:
        worktree.run(ctx)
    return ctx


def script(calls: List[Dict[str, Any]]) -> None:
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def invocations(role: str = "", label: str = "") -> List[Dict[str, Any]]:
    if not LOG.exists():
        return []
    rows = [json.loads(x) for x in LOG.read_text().splitlines() if x.strip()]
    return [r for r in rows if (not role or r["role"] == role) and (not label or r["label"] == label)]


def journal(ctx: Any) -> str:
    p = ctx.flow.path / "journal.md"
    return p.read_text() if p.exists() else ""


DROP = "dropped affected tickets"


def q(qid: str, kind: str = "behaviour", rec: str = "a", a_affects: Any = None, b_affects: Any = None,
      **extra: Any) -> Dict[str, Any]:
    opt_a = {"id": "a", "label": "Option A", "consequence": "A changes the module"}
    opt_b = {"id": "b", "label": "Option B", "consequence": "B adds a file"}
    if a_affects is not None:
        opt_a["affects"] = a_affects
    if b_affects is not None:
        opt_b["affects"] = b_affects
    doc = {"id": qid, "question": "Question %s?" % qid, "context": "While planning src/mod.py the step hit %s." % qid,
           "options": [opt_a, opt_b], "recommended": rec, "kind": kind, "reversible": True, "themes": ["reuse"]}
    doc.update(extra)
    return doc


def verdict(qid: str, outcome: str = "none", pid: str = "", option: str = "") -> Dict[str, Any]:
    return {"role": "resolver", "label": qid, "output": {"results": [
        {"question_id": qid, "outcome": outcome, "principle_id": pid, "option_id": option, "reason": "n/a"}]}}


def save_set(ctx: Any, *nums: int) -> None:
    ctx.flow.set_data("siblings", {"issues": {str(n): {"title": "t%d" % n, "relation": "issue"} for n in nums},
                                   "read_at": "2026-12-05T00:00:00Z", "degraded": []})


def opts(card: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {o["id"]: o for o in card["options"]}


# ---- S: schema ---------------------------------------------------------------------------------
h.test_result("S1: option with a valid affects validates",
              schemas.validate(q("s1", a_affects=[{"issue": 12, "how": "changes its helper"}]), schemas.QUESTION) == [])
h.test_result("S2: an unknown key in an entry is rejected",
              schemas.validate(q("s2", a_affects=[{"issue": 12, "how": "x", "title": "y"}]), schemas.QUESTION) != [])
for label, entry in (("no how", {"issue": 12}), ("empty how", {"issue": 12, "how": ""}),
                     ("string issue", {"issue": "12", "how": "x"}), ("bool issue", {"issue": True, "how": "x"})):
    h.test_result("S3: %s is rejected" % label, schemas.validate(q("s3", a_affects=[entry]), schemas.QUESTION) != [])
h.test_result("S4: options with no affects key still validate", schemas.validate(q("s4"), schemas.QUESTION) == [])

# ---- F: filter_affects ---------------------------------------------------------------------------
fa = questions.filter_affects
h.test_result("F1: a kept entry is stripped", fa([{"issue": 12, "how": " a "}], {12}, 679) == ([{"issue": 12, "how": "a"}], []),
              repr(fa([{"issue": 12, "how": " a "}], {12}, 679)))
h.test_result("F2: not in the set", fa([{"issue": 13, "how": "a"}], {12}, 679) == ([], ["#13: not in the sibling set"]))
h.test_result("F3: this ticket is dropped even when allowed",
              fa([{"issue": 679, "how": "a"}], {679, 12}, 679) == ([], ["#679: this ticket"]))
h.test_result("F4: non-dict entry", fa(["x"], {12}, 1) == ([], ["entry 1: not an object"]), repr(fa(["x"], {12}, 1)))
h.test_result("F4: bool issue", fa([{"issue": True, "how": "a"}], {1, 12}, 5) == ([], ["entry 1: issue is not a whole number"]))
h.test_result("F4: string issue", fa([{"issue": "12", "how": "a"}], {12}, 1) == ([], ["entry 1: issue is not a whole number"]))
h.test_result("F4: blank how", fa([{"issue": 12, "how": "  "}], {12}, 1) == ([], ["#12: no how line"]))
h.test_result("F4: how not a string", fa([{"issue": 12, "how": 3}], {12}, 1) == ([], ["#12: no how line"]))
kept, why = fa([{"issue": 12, "how": "first"}, {"issue": 12, "how": "second"}], {12}, 1)
h.test_result("F5: a repeated issue keeps the first", kept == [{"issue": 12, "how": "first"}] and why == ["#12: named twice"], repr((kept, why)))
kept, why = fa([{"issue": i, "how": "h%d" % i} for i in range(20, 27)], set(range(20, 27)), 1)
h.test_result("F6: seven allowed keep five and two over-the-limit reasons",
              [k["issue"] for k in kept] == [20, 21, 22, 23, 24] and len(why) == 2 and all(w.endswith("over the limit of 5") for w in why),
              repr((kept, why)))
h.test_result("F6: AFFECTS_MAX is 5", questions.AFFECTS_MAX == 5)
h.test_result("F7: None gives nothing", fa(None, {12}, 1) == ([], []))
h.test_result("F7: a non-list is reported", fa("x", {12}, 1) == ([], ["affects is not a list"]))
h.test_result("F: an empty list gives nothing", fa([], {12}, 1) == ([], []))
ctx = make_ctx()
h.test_result("F8: nothing saved gives an empty frozenset", questions.allowed_issues(ctx.flow) == frozenset()
              and isinstance(questions.allowed_issues(ctx.flow), frozenset))
ctx.flow.set_data("siblings", {"issues": {"12": {"title": "a", "relation": "issue"}, "40": {"title": "b", "relation": "pr"}},
                               "read_at": "x", "degraded": []})
h.test_result("F8: string keys become ints", questions.allowed_issues(ctx.flow) == frozenset({12, 40}), repr(questions.allowed_issues(ctx.flow)))
ctx.flow.set_data("siblings", {"issues": {"12": {}, "junk": {}}, "read_at": "x", "degraded": []})
h.test_result("F8: a key that is not a number is skipped", questions.allowed_issues(ctx.flow) == frozenset({12}))

# ---- C: cards and rendering ----------------------------------------------------------------------
ctx = make_ctx()
save_set(ctx, 12)
card = questions.build_card(ctx, "plan", q("c1", a_affects=[{"issue": 12, "how": "a"}, {"issue": 99, "how": "b"}]))
h.test_result("C1: only the allowed entry stays", opts(card)["a"].get("affects") == [{"issue": 12, "how": "a"}], repr(opts(card)["a"]))
h.test_result("C1: build_card journals nothing", DROP not in journal(ctx))
ctx2 = make_ctx()
card2 = questions.build_card(ctx2, "plan", q("c2", a_affects=[{"issue": 12, "how": "a"}]))
h.test_result("C2: no saved set means no affects key (fail closed)", all("affects" not in o for o in card2["options"]), repr(card2["options"]))

plain = questions.build_card(ctx, "plan", q("c3"))
h.test_result("C3: no affects, no key on any option", all("affects" not in o for o in plain["options"]))
h.test_result("C3: render has no 'Affects #'", "Affects #" not in "\n".join(questions._render_card(plain)))
allgone = questions.build_card(ctx, "plan", q("c3", a_affects=[{"issue": 99, "how": "x"}], b_affects=[]))
h.test_result("C3: all entries dropped renders exactly like a card with none",
              questions._render_card(allgone) == questions._render_card(plain)
              and all("affects" not in o for o in allgone["options"]))

lines = questions._render_card(card)
h.test_result("C4: the kept entry renders as '  - Affects #12: a'", "  - Affects #12: a" in lines, repr(lines))
h.test_result("C4: nothing renders for #99", "#99" not in "\n".join(lines))
save_set(ctx, 12, 13, 14)
three = questions.build_card(ctx, "plan", q("c4", a_affects=[{"issue": 12, "how": "one"}, {"issue": 13, "how": "two"}, {"issue": 14, "how": "three"}]))
l3 = [x for x in questions._render_card(three) if "Affects #" in x]
h.test_result("C4: N kept entries give N lines in order", l3 == ["  - Affects #12: one", "  - Affects #13: two", "  - Affects #14: three"], repr(l3))
imp = questions.build_card(ctx, "plan", q("c5", a_affects=[{"issue": 12, "how": "A-AFFECT"}]))
imp["options"][0]["impact"] = "IMPACT-LINE-TEXT"
txt = "\n".join(questions._render_card(imp))
h.test_result("C5: impact lines come before the Affects line", "IMPACT-LINE-TEXT" in txt and "Affects #12: A-AFFECT" in txt
              and txt.index("IMPACT-LINE-TEXT") < txt.index("Affects #12: A-AFFECT"), txt)
rt = json.loads(json.dumps(three))
h.test_result("C6: a card with affects survives a json round trip with int issues",
              rt == three and all(isinstance(a["issue"], int) for a in opts(rt)["a"]["affects"]))
md = questions.render_md({"stage": "plan", "status": "open", "cards": [three]})
h.test_result("C: render_md carries the Affects lines", "Affects #12: one" in md, md[-300:])

# ---- R: resolve journaling -----------------------------------------------------------------------
ctx = make_ctx()
save_set(ctx, 12)
questions.build_card(ctx, "plan", q("r1"))  # an extra completeness build, like plan.py makes
script([verdict("r1")])
auto, human = questions.resolve(ctx, "plan", [q("r1", a_affects=[{"issue": 99, "how": "x"}])])
j = journal(ctx)
h.test_result("R1: exactly one drop line naming the reason", j.count(DROP) == 1 and "#99: not in the sibling set" in j, j)
h.test_result("R1: the waiting card has no affects", len(human) == 1 and all("affects" not in o for o in human[0]["options"]))

ctx = make_ctx()
save_set(ctx, 12)
script([verdict("r2")])
auto, human = questions.resolve(ctx, "plan", [q("r2", a_affects=[{"issue": 12, "how": "fine"}])])
h.test_result("R2: all allowed gives no drop line", DROP not in journal(ctx))
h.test_result("R2: the kept entry is on the card", len(human) == 1 and opts(human[0])["a"].get("affects") == [{"issue": 12, "how": "fine"}])

ctx = make_ctx()
save_set(ctx, 12)
script([verdict("r3")])
repaired: List[Any] = []


def fix(items: Any) -> Any:
    repaired.append(items)
    return [q("r3", b_affects=[{"issue": 98, "how": "bad"}])]


auto, human = questions.resolve(ctx, "plan", [q("r3", context="", a_affects=[{"issue": 12, "how": "ok original"}])], repair=fix)
j = journal(ctx)
h.test_result("R3: repair ran once", len(repaired) == 1)
h.test_result("R3: the final card has none of the replacement's out-of-set affects, and nothing restored from the original",
              len(human) == 1 and all("affects" not in o for o in human[0]["options"]), repr(human[0]["options"] if human else None))
h.test_result("R3: exactly one drop line, about the replacement", j.count(DROP) == 1 and "#98" in j, j)

ctx = make_ctx()
save_set(ctx, 12)
script([verdict("r3b", "decides", "P-x", "a")])
auto, human = questions.resolve(ctx, "plan", [q("r3b", "detail", a_affects=[{"issue": 99, "how": "x"}])])
h.test_result("R: an auto-answered question journals its drops once", "r3b" in auto and journal(ctx).count(DROP) == 1, journal(ctx))

# R4: rebuttal replies cannot change options
ctx = make_ctx()
save_set(ctx, 12)
driver_q = q("r4")
reply = dict(driver_q, options=[dict(o, affects=[{"issue": 12, "how": "sneaky"}]) for o in driver_q["options"]], recommended="b")
out = plan._take_model_fields(ctx, driver_q, reply)
h.test_result("R4: _take_model_fields leaves the driver's options unchanged", out["options"] == driver_q["options"]
              and all("affects" not in o for o in out["options"]), repr(out["options"]))

# R5: a merged review card keeps only the first member's filtered affects
ctx = make_ctx()
save_set(ctx, 12)
first = q("r5-1", a_affects=[{"issue": 12, "how": "first one"}, {"issue": 99, "how": "gone"}])
first["options"][0]["id"], first["options"][1]["id"] = "fix", "leave"
first["recommended"] = "fix"
second = q("r5-2", a_affects=[{"issue": 12, "how": "SECOND-MEMBER"}])
second["options"][0]["id"], second["options"][1]["id"] = "fix", "leave"
second["recommended"] = "fix"
fnd = lambda i: {"id": i, "title": "t " + i, "lens": "Uncle Bob"}  # noqa: E731
merged = review_merge.merge_question([(first, fnd("r5-1"), ["src/a.py"]), (second, fnd("r5-2"), ["src/a.py"])])
mcard = questions.build_card(ctx, "review", merged)
fixopt = opts(mcard)["fix"]
h.test_result("R5: merged card keeps only #12 from the first member", fixopt.get("affects") == [{"issue": 12, "how": "first one"}], repr(fixopt.get("affects")))
h.test_result("R5: the second member's affects do not appear", "SECOND-MEMBER" not in json.dumps(mcard))

# ---- B7 / B8: the plan prompt ----------------------------------------------------------------------
NICK, RACHEL, TARA = "North Star Nick", "Rachel", "Tara TypeSafe"
SEATED = [NICK, RACHEL, TARA]


def good_plan() -> Dict[str, Any]:
    return {"goal": "Add the thing", "non_goals": [],
            "acceptance_criteria": [{"id": "c1", "text": "The thing works"}, {"id": "c2", "text": "The thing is tested"}],
            "units": [{"id": "u1", "title": "Core", "files": ["src/mod.py"], "steps": ["write it"], "acceptance": ["c1"]},
                      {"id": "u2", "title": "Tests", "files": ["tests/test_mod.py"], "steps": ["test it"],
                       "acceptance": ["c2"], "after": ["u1"]}],
            "interfaces": [], "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_mod.py", "home": "tests/test_mod.py"}]}


def plan_script() -> List[Dict[str, Any]]:
    return ([{"role": "plan_router", "output": {"experts": [RACHEL, TARA]}}]
            + [{"role": "plan_expert", "label": n, "output": {"advice": ["ADVICE-" + n]}} for n in SEATED]
            + [{"role": "plan_synthesis", "label": "synthesis", "output": {"status": "done", "plan": good_plan()}},
               {"role": "plan_auditor", "output": {"verdict": "pass"}}])


EMPTY_NOTE = "No sibling tickets"
orig_fleet = epic_rulings.group_of

# siblings exist: an epic sibling (680), also an open issue 700 (local provider reads origin/flow3/issues)
ctx = make_ctx(True, extra_issues={680: "Fleet sibling title", 700: "Other open issue title"})
epic_rulings.group_of = lambda repo, issue: {"repo": repo, "id": "epic-1", "epic": 1, "tickets": [{"issue": ctx.issue}, {"issue": 680}]}  # type: ignore[assignment]
try:
    script(plan_script())
    res = plan.run(ctx)
finally:
    epic_rulings.group_of = orig_fleet  # type: ignore[assignment]
synth = invocations("plan_synthesis")
sp = synth[0]["prompt"] if synth else ""
h.test_result("B7: the plan ran to synthesis", bool(synth), repr(res))
h.test_result("B7: synthesis prompt carries the epic sibling line", "#680 (same epic)" in sp and "Fleet sibling title" in sp, sp[-1500:])
h.test_result("B7: synthesis prompt carries the open issue line", "#700 (open issue)" in sp)
h.test_result("B7: synthesis prompt never lists this ticket as a sibling", ("#%d (" % ctx.issue) not in sp)
h.test_result("B7: synthesis prompt has a fenced block", "[s-" in sp and "] begin" in sp and "] end" in sp)
others = [r["prompt"] for r in invocations("plan_expert")] + [r["prompt"] for r in invocations("plan_router")]
h.test_result("B7: expert and router prompts do not carry the block", others and all("[s-" not in p and "#680" not in p for p in others))
h.test_result("B7: the saved set is in flow data", "680" in ctx.flow.data("siblings").get("issues", {}))

# no siblings at all: the empty note
ctx = make_ctx(True)
epic_rulings.group_of = lambda repo, issue: None  # type: ignore[assignment]
try:
    script(plan_script())
    plan.run(ctx)
finally:
    epic_rulings.group_of = orig_fleet  # type: ignore[assignment]
sp = (invocations("plan_synthesis") or [{"prompt": ""}])[0]["prompt"]
h.test_result("B7: with no siblings the synthesis prompt has the empty-block note", EMPTY_NOTE in sp and "Leave `affects` out" in sp, sp[-800:])
h.test_result("B7: with no siblings there are no entry lines", "\n- #" not in sp)

# B8: list_open fails; the plan still reaches synthesis
ctx = make_ctx(True)


def boom(limit: int) -> Any:
    raise RuntimeError("gh is down")


ctx.provider.list_open = boom  # type: ignore[assignment]
epic_rulings.group_of = lambda repo, issue: None  # type: ignore[assignment]
err = None
try:
    script(plan_script())
    res = plan.run(ctx)
except Exception as exc:  # noqa: BLE001
    err, res = exc, None
finally:
    epic_rulings.group_of = orig_fleet  # type: ignore[assignment]
sp = (invocations("plan_synthesis") or [{"prompt": ""}])[0]["prompt"]
h.test_result("B8: a failed list_open does not stop the plan", err is None and bool(invocations("plan_synthesis")), repr((err, res)))
h.test_result("B8: the prompt says the read failed", "No sibling tickets could be read" in sp and "gh is down" in sp, sp[-800:])

# Adversary F1: `how` is model text; it is kept as one bounded line, so it adds no lines to the card.
kept, why = questions.filter_affects([{"issue": 5, "how": "ok\n- `fake` Injected: X\n- Reversible later: yes"},
                                      {"issue": 6, "how": "z" * 1000}, {"issue": 7, "how": " \n\t "}],
                                     frozenset({5, 6, 7}), 1)
h.test_result("F1: a multi-line how is flattened to one line", kept and "\n" not in kept[0]["how"], repr(kept))
h.test_result("F1: a long how is cut to AFFECTS_HOW_MAX",
              len(kept) > 1 and len(kept[1]["how"]) == questions.AFFECTS_HOW_MAX, repr([len(k["how"]) for k in kept]))
h.test_result("F1: a whitespace-only how is dropped", why == ["#7: no how line"], repr(why))

# Adversary F2: a huge `affects` list gives one bounded journal line.
ctx = make_ctx()
save_set(ctx, 5)
questions._journal_affects(ctx, "plan", {"id": "q-big", "options": [
    {"id": "a", "label": "A", "consequence": "c", "affects": [{"issue": 9000 + i, "how": "h"} for i in range(5000)]}]})
line = [ln for ln in journal(ctx).splitlines() if "q-big" in ln]
h.test_result("F2: one journal line, capped with an (and K more) tail",
              len(line) == 1 and "(and 4990 more)" in line[0] and len(line[0]) < 2000, repr([len(x) for x in line]))

h.summarize_and_exit()
