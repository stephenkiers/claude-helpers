#!/usr/bin/env python3
"""
Spec-blind tests for merging overlapping review cards (#639): the card_matcher role, merged cards with
`covers` and a `split` option, answer fan-out to every covered finding, per-option impact, the dissent
line, collapsed prior decisions and the shared-risk section. No real model is called: the fake claude binary
(tests/flow3_fake_claude.py) answers, scripted per scenario by role.

Test names carry the plan's test number as "T<n>".
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from types import SimpleNamespace
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-review-merge-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, heal, principles, questions, repoconfig, runner, schemas  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import review  # noqa: E402
from scripts.flow3.types import Answer, FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 merged review cards")
_COUNTER = [0]

SPEC_FILE = "tests/test_flow3_front_door.py"
OTHER_SPEC_FILE = "tests/test_flow3_other_door.py"
IDS = ["r1-1", "r1-2", "r1-4", "r1-5", "r1-10"]
FOUR = ["r1-1", "r1-4", "r1-5", "r1-10"]
TITLES = {
    "r1-1": "the Plan tab has no test",
    "r1-2": "the cancel button is not covered",
    "r1-4": "no assertion on the Plan tab heading",
    "r1-5": "the Plan tab can render empty unnoticed",
    "r1-10": "nothing proves the Plan tab opens",
}
SAME = {"groups": [{"finding_ids": FOUR, "same_because": "same untested tab"}]}


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A sandbox repo (the clone is the worktree), a flow with a plan and a base sha, and its Ctx."""

    def __init__(self) -> None:
        _COUNTER[0] += 1
        n = 700 + _COUNTER[0]
        origin = TMP / ("o%d.git" % n)
        self.clone = TMP / ("c%d" % n)
        text = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal}\n"
        self.base = seeded_repo(TMP, origin, self.clone, {".claude/flow.yaml": text, "README.md": "hi\n"})
        repoconfig.external_config_file(self.clone).parent.mkdir(parents=True, exist_ok=True)  # trust only counts outside
        repoconfig.external_config_file(self.clone).write_text(text)
        issues = origin / "flow3" / "issues"
        issues.mkdir(parents=True)
        (issues / ("%d.md" % n)).write_text("# Review ticket\n\nBody.\n")
        self.flow = FlowDir.create(repoconfig.repo_name(self.clone), n, "Review ticket", self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set_data("worktree", {"base_sha": self.base})
        self.flow.set_data("plan", {"plan": {"goal": "Add the front door tabs.", "non_goals": ["Rewrite b"]}})
        self.ctx = context.build(self.flow)

    def commit(self, rel: str, text: str, msg: str = "work") -> str:
        p = self.clone / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", msg], self.clone)
        return sh(["git", "rev-parse", "HEAD"], self.clone)

    @property
    def journal(self) -> str:
        p = self.flow.path / "journal.md"
        return p.read_text() if p.exists() else ""

    def steps_text(self) -> str:
        return "".join(p.read_text() for p in sorted((self.flow.path / "steps").glob("*review*.md")))


def script(calls: List[Dict[str, Any]]) -> None:
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def invocations(role: Optional[str] = None) -> List[Dict[str, Any]]:
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


def finding(fid: str, severity: str = "medium", lens: str = "Uncle Bob") -> Dict[str, Any]:
    return {"id": fid, "lens": lens, "file": SPEC_FILE, "line": 3, "severity": severity,
            "title": TITLES[fid], "detail": "detail of " + TITLES[fid], "suggestion": "suggest " + TITLES[fid]}


def matcher(groups: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    return {"role": "card_matcher", "output": {"groups": groups or []}}


def verdicts(ids: List[str]) -> Dict[str, Any]:
    return {"role": "verifier", "output": {"verdicts": [
        {"finding_id": k, "verdict": "confirmed", "evidence": "looked at the code", "command": ""} for k in ids]}}


def triage(doing: Dict[str, List[str]], needs_you: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    return {"role": "triage", "output": {
        "doing_it": [{"finding_id": f, "fix": "do the fix for " + f, "files": files} for f, files in doing.items()],
        "needs_you": needs_you or [], "needs_measurement": [], "deferred": [], "gut_check": "none"}}


def triage_question(fid: str, option_ids: Optional[List[str]] = None, with_impact: bool = False) -> Dict[str, Any]:
    ids = option_ids or ["fix", "leave"]
    options = []
    for oid in ids:
        o = {"id": oid, "label": "Option %s" % oid, "consequence": "consequence of %s" % oid}
        if with_impact:
            o["impact"] = "impact of %s" % oid
        options.append(o)
    return {"finding_id": fid, "question": {
        "id": "whatever", "question": "Should %s be fixed?" % fid, "context": "Found in src/a.py by a reviewer.",
        "options": options, "recommended": ids[0], "kind": "behaviour", "reversible": True}}


def spec_question(fid: str, named: List[str], lens: str) -> Dict[str, Any]:
    """A rich risk card on a spec-test finding, the shape review built for these before #1067 made them cardless."""
    opt = lambda oid, label: {"id": oid, "label": label, "consequence": "c-" + oid, "impact": "i-" + oid}  # noqa: E731
    return {"finding_id": fid, "question": {
        "id": fid, "question": "Let a fixer edit the spec test to fix this review finding: %s?" % TITLES[fid],
        "context": "A reviewer (%s) reported a problem in %s." % (lens, ", ".join(named)),
        "options": [opt("fix", "Let a fixer edit the test"), opt("leave", "Leave as-is")],
        "recommended": "fix", "kind": "risk", "reversible": True, "risk": "The test may prove less.",
        "impact": "Fix now, or keep the proof and ship it open.",
        "expert_views": [{"expert": lens, "favours": "fix", "why": TITLES[fid]}],
        "recommendation_reason": {"why_this": "only an allowed fixer can change it",
                                  "relied_on": [{"expert": lens, "part": "argument", "option": "fix"}],
                                  "accepted_costs": ["less proof"], "dissent": "",
                                  "would_change_if": "the fix loosened an assertion"},
        "themes": ["review", "spec-tests"]}}


def fixture(ids: Optional[List[str]] = None, *, severities: Optional[Dict[str, str]] = None,
            lenses: Optional[Dict[str, str]] = None, extra_protected: Optional[List[str]] = None,
            files: Optional[Dict[str, List[str]]] = None, needs_you: Optional[List[Dict[str, Any]]] = None,
            reply: Optional[Dict[str, Any]] = None, matcher_entry: Optional[Dict[str, Any]] = None) -> Box:
    """
    The 636 fixture: five confirmed medium findings against the flow's own spec test, each a rich risk card
    (spec_question) unless `needs_you` gives its own. The review round is seeded just before verification.
    """
    ids = ids or list(IDS)
    severities = severities or {}
    lenses = lenses or {}
    files = files or {}
    box = Box()
    head = box.commit("src/a.py", "a = 1\n")
    box.commit(SPEC_FILE, "def test_a():\n    assert True\n")
    head = box.commit(OTHER_SPEC_FILE, "def test_b():\n    assert True\n")
    box.flow.set("protected", [SPEC_FILE] + list(extra_protected or []))
    found = [dict(finding(i, severities.get(i, "medium"), lenses.get(i, "Uncle Bob")), file=files.get(i, [SPEC_FILE])[0])
             for i in ids]
    box.flow.set_data("review", {"rounds": [], "phase": "promoted", "current": {
        "round": 0, "from": box.base, "to": head, "sweep": {}, "findings": found, "promoted": []}})
    asked = {q["finding_id"] for q in needs_you or []}
    cards = list(needs_you or []) + [spec_question(i, files.get(i, [SPEC_FILE]), lenses.get(i, "Uncle Bob"))
                                     for i in ids if i not in asked]
    calls = [verdicts(ids), triage({}, cards)]
    if matcher_entry is not None:
        calls.append(matcher_entry)
    elif reply is not None:
        calls.append(matcher(reply["groups"]))
    script(calls)
    return box


def go(box: Box) -> Any:
    """Run the review step; an exception is a red test (not a crash of the suite) and reads as kind "raised"."""
    try:
        return review.run(box.ctx)
    except Exception as exc:  # noqa: BLE001 - reported as a failing test, then the suite goes on
        h.test_result("review step raised no exception", False, "%s: %s" % (type(exc).__name__, exc))
        return SimpleNamespace(kind="raised", info={})


def answer(box: Box, text: str) -> None:
    """Reply to the open batch; a missing batch is a red test, not a crash of the suite."""
    try:
        questions.apply_reply(box.ctx, text)
    except Exception as exc:  # noqa: BLE001 - reported as a failing test, then the suite goes on
        h.test_result("reply %r was applied" % text, False, "%s: %s" % (type(exc).__name__, exc))


def cards_of(box: Box, only_open: bool = True) -> Dict[str, Dict[str, Any]]:
    batch = questions.open_batch(box.flow) or {}
    return {c["id"]: c for c in batch.get("cards", []) if not only_open or c.get("status") == "open"}


def cover_ids(card: Dict[str, Any]) -> List[str]:
    return [c["finding_id"] for c in card.get("covers") or []]


def option_ids(card: Dict[str, Any]) -> List[str]:
    return [o["id"] for o in card.get("options") or []]


def rnd0(box: Box) -> Dict[str, Any]:
    return box.flow.data("review")["rounds"][0]


def plain_card(box: Box, stage: str = "review", **question_extra: Any) -> Dict[str, Any]:
    q: Dict[str, Any] = {
        "id": "q1", "question": "Which way?", "context": "Writing the thing.",
        "options": [{"id": "fix", "label": "Fix it", "consequence": "C"},
                    {"id": "leave", "label": "Leave as-is", "consequence": "C2"}],
        "recommended": "fix", "kind": "behaviour", "reversible": True, "themes": ["review"]}
    q.update(question_extra)
    return questions.build_card(box.ctx, stage, q, purpose="Because the ticket says so.")


# ---- T1, T2, T3: the 636 merge, the fan-out and the ledger ---------------------------------------

box = fixture(reply=SAME)
ledger_before = len(principles.read_decisions(box.ctx.repo))
res = go(box)
cards = cards_of(box)
c1, c2 = cards.get("r1-1") or {}, cards.get("r1-2") or {}
h.test_result("T1: the run needs the human", res.kind == "needs_human", str(res))
h.test_result("T1: exactly 2 open cards, r1-1 and r1-2", sorted(cards) == ["r1-1", "r1-2"], str(sorted(cards)))
h.test_result("T1: r1-1 covers the four findings in order", cover_ids(c1) == FOUR, str(c1.get("covers")))
h.test_result("T1: r1-1 options are fix, leave, split", option_ids(c1) == ["fix", "leave", "split"], str(option_ids(c1)))
fix_consequence = next((o["consequence"] for o in c1.get("options", []) if o["id"] == "fix"), "")
h.test_result("T1: the fix consequence says 4 findings and names every title",
              "4 findings" in fix_consequence and all(TITLES[i] in fix_consequence for i in FOUR), fix_consequence)
h.test_result("T1: the decision says 4 findings", "4 findings" in str(c1.get("decision")), str(c1.get("decision")))
h.test_result("T1: r1-2 is a plain card with fix and leave", option_ids(c2) == ["fix", "leave"] and not c2.get("covers"),
              str(c2.get("covers")) + str(option_ids(c2)))

answer(box, "r1-1: fix\nr1-2: leave")
res = go(box)
rnd = rnd0(box) if box.flow.data("review").get("rounds") else {}
answers = rnd.get("answers", {})
h.test_result("T2: the round finishes", res.kind == "done" and bool(rnd), str(res))
h.test_result("T2: the four covered findings are answered fix by the human",
              all(answers.get(i, {}).get("option_id") == "fix" and answers.get(i, {}).get("source") == "human"
                  for i in FOUR), str(answers))
h.test_result("T2: r1-2 is answered leave", answers.get("r1-2", {}).get("option_id") == "leave", str(answers))
doing = {i["finding_id"]: i for i in (rnd.get("triage") or {}).get("doing_it", [])}
h.test_result("T2: doing_it holds the four fix ids, each with the spec file",
              sorted(doing) == sorted(FOUR) and all(doing[i]["files"] == [SPEC_FILE] for i in doing), str(doing))
h.test_result("T2: deferred holds r1-2",
              [i["finding_id"] for i in (rnd.get("triage") or {}).get("deferred", [])] == ["r1-2"], str(rnd.get("triage")))
h.test_result("T2: human_fix_ids returns the four fix ids", sorted(review.human_fix_ids(rnd)) == sorted(FOUR),
              str(review.human_fix_ids(rnd)))
h.test_result("T2: the round records 5 cards before and 2 after",
              rnd.get("cards_before_merge") == 5 and rnd.get("cards_after_merge") == 2,
              "%s %s" % (rnd.get("cards_before_merge"), rnd.get("cards_after_merge")))
h.test_result("T2: the step record has the cards-asked section",
              "Round 0: cards asked" in box.steps_text()
              and "5 findings needed you; they were asked as 2 cards." in box.steps_text(), box.steps_text()[-600:])
rows = principles.read_decisions(box.ctx.repo)[ledger_before:]
h.test_result("T3: exactly 2 ledger rows, ids r1-1 and r1-2", sorted(r.get("id") for r in rows) == ["r1-1", "r1-2"],
              str([r.get("id") for r in rows]))

# ---- T4: a structurally incompatible proposal is split back --------------------------------------

box = fixture(reply=SAME, extra_protected=[OTHER_SPEC_FILE], files={"r1-4": [OTHER_SPEC_FILE]})
res = go(box)
cards = cards_of(box)
h.test_result("T4: a different protected file rejects the whole proposal: 5 singleton cards",
              res.kind == "needs_human" and sorted(cards) == sorted(IDS) and all(len(c.get("covers") or []) <= 1 for c in cards.values()),
              str(sorted(cards)))
h.test_result("T4: the journal says they are asked separately", "they are asked separately" in box.journal, box.journal[-500:])

box = fixture(reply={"groups": [{"finding_ids": ["r1-1", "r1-4"], "same_because": "same"}]},
              needs_you=[triage_question("r1-4", option_ids=["x", "y"])])
res = go(box)
cards = cards_of(box)
h.test_result("T4: differing option ids merge nothing",
              res.kind == "needs_human" and sorted(cards) == sorted(IDS) and all(len(c.get("covers") or []) <= 1 for c in cards.values()),
              str(sorted(cards)))
h.test_result("T4: that journal also says they are asked separately", "they are asked separately" in box.journal,
              box.journal[-500:])

# ---- T5: a matcher failure leaves all cards unmerged ---------------------------------------------

box = fixture(matcher_entry={"role": "card_matcher", "mode": "api_error", "status": 400})
res = go(box)
cards = cards_of(box)
h.test_result("T5: no stop, the run still needs the human", res.kind == "needs_human", str(res))
h.test_result("T5: 5 open cards, none merged", sorted(cards) == sorted(IDS)
              and all(len(c.get("covers") or []) <= 1 for c in cards.values()), str(sorted(cards)))
h.test_result("T5: the journal says the cards could not be grouped", "Could not group the review cards" in box.journal,
              box.journal[-500:])

# ---- T6: no matcher call without candidates ------------------------------------------------------

box = fixture(ids=["r1-1"], reply=SAME)
res = go(box)
h.test_result("T6: a single needs_you finding makes no card_matcher call",
              res.kind == "needs_human" and invocations("card_matcher") == [], str(invocations("card_matcher")))

# ---- T7: CRITICAL and security findings are never merged -----------------------------------------

box = fixture(reply=SAME, severities={"r1-4": "critical"}, lenses={"r1-5": "Security Sage"})
res = go(box)
cards = cards_of(box)
prompts = " ".join(r["prompt"] for r in invocations("card_matcher"))
h.test_result("T7: four open cards", sorted(cards) == sorted(["r1-1", "r1-2", "r1-4", "r1-5"]), str(sorted(cards)))
h.test_result("T7: r1-1 covers only r1-1 and r1-10", cover_ids(cards.get("r1-1") or {}) == ["r1-1", "r1-10"],
              str((cards.get("r1-1") or {}).get("covers")))
h.test_result("T7: r1-2, r1-4 and r1-5 stand alone",
              all(len((cards.get(i) or {}).get("covers") or []) <= 1 for i in ("r1-2", "r1-4", "r1-5")), str(sorted(cards)))
h.test_result("T7: the matcher prompt never names r1-4 or r1-5",
              bool(prompts) and "r1-4" not in prompts and "r1-5" not in prompts, prompts[:500])

# ---- T8: split ----------------------------------------------------------------------------------

box = fixture(reply=SAME)
go(box)
ledger_before = len(principles.read_decisions(box.ctx.repo))
answer(box, "r1-1: split\nr1-2: leave")
res = go(box)
cards = cards_of(box)
h.test_result("T8: after split the run needs the human again", res.kind == "needs_human", str(res))
h.test_result("T8: the new batch holds the four findings as separate cards", sorted(cards) == sorted(FOUR), str(sorted(cards)))
h.test_result("T8: no split option and no merged card remains",
              all("split" not in option_ids(c) and len(c.get("covers") or []) <= 1 for c in cards.values()),
              str({k: option_ids(c) for k, c in cards.items()}))
h.test_result("T8: no ledger row answers split",
              not [r for r in principles.read_decisions(box.ctx.repo)[ledger_before:] if r.get("answer") == "split"])
answer(box, "\n".join("%s: fix" % i for i in FOUR))
res = go(box)
rnd = rnd0(box) if box.flow.data("review").get("rounds") else {}
triage_after = rnd.get("triage") or {}
h.test_result("T8: the round finishes with the four in doing_it and r1-2 deferred",
              res.kind == "done"
              and sorted(i["finding_id"] for i in triage_after.get("doing_it", [])) == sorted(FOUR)
              and [i["finding_id"] for i in triage_after.get("deferred", [])] == ["r1-2"], str(triage_after))
h.test_result("T8: the round's split list is r1-1", rnd.get("split") == ["r1-1"], str(rnd.get("split")))

# ---- T9: a pre-upgrade persisted wait resumes -----------------------------------------------------

box = fixture(ids=["r1-1", "r1-2"], reply={"groups": []})
go(box)
data = box.flow.data("review")
cur = data["current"]
for key in ("groups", "cards_before_merge", "cards_after_merge", "split"):
    cur.pop(key, None)
box.flow.set_data("review", data)
batch_path = questions._batch_path(box.flow)
if batch_path.exists():
    batch = json.loads(batch_path.read_text())
    for card in batch["cards"]:
        card.pop("covers", None)
        card.pop("impact", None)
        for o in card["options"]:
            o.pop("impact", None)
    batch_path.write_text(json.dumps(batch))
else:
    h.test_result("T9: the setup run left an open batch to downgrade", False, "no questions.json")
h.test_result("T9: the saved wait is pre-upgrade: asked, no groups, two per-finding cards",
              cur.get("asked") is True and "groups" not in cur and sorted(cards_of(box)) == ["r1-1", "r1-2"])
answer(box, "r1-1: fix\nr1-2: leave")
res = go(box)
rnd = rnd0(box) if box.flow.data("review").get("rounds") else {}
h.test_result("T9: the round finishes", res.kind == "done" and bool(rnd), str(res))
h.test_result("T9: answers apply per finding as before",
              (rnd.get("answers") or {}).get("r1-1", {}).get("option_id") == "fix"
              and (rnd.get("answers") or {}).get("r1-2", {}).get("option_id") == "leave"
              and [i["finding_id"] for i in (rnd.get("triage") or {}).get("doing_it", [])] == ["r1-1"]
              and [i["finding_id"] for i in (rnd.get("triage") or {}).get("deferred", [])] == ["r1-2"], str(rnd.get("answers")))
h.test_result("T9: both counts are 2", rnd.get("cards_before_merge") == 2 and rnd.get("cards_after_merge") == 2,
              "%s %s" % (rnd.get("cards_before_merge"), rnd.get("cards_after_merge")))

# ---- T10: merged cards are never auto-answered ------------------------------------------------------

box = Box()
detail_q = {"id": "d1", "question": "Which name for the helper?", "context": "Writing the helper in src/a.py.",
            "options": [{"id": "a", "label": "Name A", "consequence": "It is called a."},
                        {"id": "b", "label": "Name B", "consequence": "It is called b."}],
            "recommended": "a", "kind": "detail", "reversible": True, "themes": ["naming"]}
script([])
auto, human = questions.resolve(box.ctx, "review", [dict(detail_q)])
h.test_result("T10: a plain detail question is assumed", "d1" in auto and auto["d1"].source == "assumed" and not human,
              repr((auto, human)))
box = Box()
script([])
merged_q = dict(detail_q, covers=[{"finding_id": "x1", "title": "t1", "lens": "l1"},
                                  {"finding_id": "x2", "title": "t2", "lens": "l2"}])
auto, human = questions.resolve(box.ctx, "review", [merged_q])
h.test_result("T10: the same question with two covers is never auto-answered and becomes one card",
              auto == {} and len(human) == 1, repr((auto, human)))

# ---- T11: is_merged --------------------------------------------------------------------------------

h.test_result("T11: is_merged is True for two covers", questions.is_merged({"covers": [{"finding_id": "a"}, {"finding_id": "b"}]}) is True)
h.test_result("T11: is_merged is False for one cover, none, or no key",
              not questions.is_merged({"covers": [{"finding_id": "a"}]}) and not questions.is_merged({"covers": []})
              and not questions.is_merged({}))

# ---- T12: schema ------------------------------------------------------------------------------------

good_q = {"id": "q", "question": "Q?", "context": "ctx",
          "options": [{"id": "fix", "label": "Fix", "consequence": "C", "impact": "I"},
                      {"id": "leave", "label": "Leave", "consequence": "C"}],
          "recommended": "fix", "kind": "behaviour", "reversible": True}
h.test_result("T12: a question with option impact and one without both validate",
              schemas.validate(good_q, schemas.QUESTION) == [], str(schemas.validate(good_q, schemas.QUESTION)))
no_impact = json.loads(json.dumps(good_q))
del no_impact["options"][0]["impact"]
h.test_result("T12: a question with no impact anywhere validates", schemas.validate(no_impact, schemas.QUESTION) == [])
with_covers = dict(good_q, covers=[{"finding_id": "a", "title": "T", "lens": "L"}, {"finding_id": "b", "title": "T2", "lens": "L"}])
h.test_result("T12: a question with covers validates", schemas.validate(with_covers, schemas.QUESTION) == [],
              str(schemas.validate(with_covers, schemas.QUESTION)))
bad_opt = json.loads(json.dumps(good_q))
bad_opt["options"][0]["gets"] = "x"
h.test_result("T12: an option with an unknown key is rejected", schemas.validate(bad_opt, schemas.QUESTION) != [])
h.test_result("T12: BY_ROLE maps card_matcher to CARD_MATCHER", schemas.BY_ROLE.get("card_matcher") is schemas.CARD_MATCHER)
h.test_result("T12: a matcher group of two ids validates",
              schemas.validate({"groups": [{"finding_ids": ["a", "b"]}]}, schemas.CARD_MATCHER) == [])
h.test_result("T12: a matcher group of one id is rejected",
              schemas.validate({"groups": [{"finding_ids": ["a"]}]}, schemas.CARD_MATCHER) != [])

# ---- T13: option impact render ---------------------------------------------------------------------

box = Box()
card = plain_card(box)
card["options"] = [{"id": "fix", "label": "Fix it", "consequence": "C", "impact": "I"},
                   {"id": "leave", "label": "Leave as-is", "consequence": "C2"}]
lines = questions.render_card(card)
at = lines.index("- `fix` Fix it") if "- `fix` Fix it" in lines else -1
h.test_result("T13: an option with impact renders three lines in order",
              at >= 0 and lines[at + 1:at + 3] == ["  - What you get or risk: I", "  - What changes: C"], str(lines))
h.test_result("T13: an option without impact renders one line and no impact line",
              "- `leave` Leave as-is: C2" in lines
              and sum(1 for ln in lines if "What you get or risk:" in ln) == 1, str(lines))

# ---- T14: dissent line -------------------------------------------------------------------------------

box = Box()


def reasoned(dissent: str) -> Dict[str, Any]:
    return {"why_this": "because", "relied_on": [{"expert": "Uncle Bob", "part": "argument", "option": "fix"}],
            "accepted_costs": [], "dissent": dissent, "would_change_if": "something changes"}


lines = questions.render_card(plain_card(box, "review", recommendation_reason=reasoned("")))
h.test_result("T14: review stage, empty dissent: says no expert disagreed",
              "- Remaining dissent: No expert disagreed with this." in lines, str(lines))
lines = questions.render_card(plain_card(box, "review", recommendation_reason=reasoned("D")))
h.test_result("T14: review stage, dissent D: shows it",
              "- Remaining dissent and why it does not win: D" in lines, str(lines))
lines = questions.render_card(plain_card(box, "plan", recommendation_reason=reasoned("")))
h.test_result("T14: plan stage, empty dissent: no dissent line", not [ln for ln in lines if "Remaining dissent" in ln],
              str([ln for ln in lines if "dissent" in ln]))

# ---- T15: merged card header ---------------------------------------------------------------------------

box = Box()
covers = [{"finding_id": fid, "title": TITLES[fid], "lens": "Lens %s" % fid} for fid in FOUR]
card = plain_card(box, "review", covers=covers)
lines = questions.render_card(card)
text = "\n".join(lines)
head = lines.index("**Covers 4 findings:**") if "**Covers 4 findings:**" in lines else -1
ticket = next((i for i, ln in enumerate(lines) if ln.startswith("**Ticket:**")), -1)
h.test_result("T15: the covers header comes before the ticket line", 0 <= head < ticket, str(lines[:8]))
h.test_result("T15: one line per cover",
              all("- %s (Lens %s): %s" % (fid, fid, TITLES[fid]) in lines for fid in FOUR), str(lines[:12]))
h.test_result("T15: the answer-applies sentence is shown",
              "Your answer applies to all 4 findings. Answer `split` to be asked about each one separately." in text, text[:600])

# ---- T16: prior decisions collapse before the cap ---------------------------------------------------------

box = Box()
base_row = {"flow": "f", "stage": "plan", "kind": "risk", "themes": ["spec-tests"], "options": [], "source": "human",
            "reason": "", "overruled": False, "question": "Q?"}
for issue, answer in ((600, "Do not touch it"), (601, "Ask first")):
    principles.append_decision(box.ctx.repo, dict(base_row, flow="old-%d" % issue, issue=issue, id="old-%d" % issue,
                                                  answer="x", answer_text=answer, ts="2026-10-%02dT10:00:00+00:00" % (issue - 590)))
for day in range(14, 21):
    principles.append_decision(box.ctx.repo, dict(base_row, flow="f636", issue=636, id="r0-%d" % day, answer="fix",
                                                  answer_text="Let a fixer edit the test",
                                                  ts="2026-11-%02dT10:00:00+00:00" % day))
card = questions.build_card(box.ctx, "review", {
    "id": "q1", "question": "Which way?", "context": "ctx",
    "options": [{"id": "fix", "label": "Fix it", "consequence": "C"}, {"id": "leave", "label": "Leave", "consequence": "C2"}],
    "recommended": "fix", "kind": "risk", "reversible": True, "themes": ["spec-tests"], "risk": "R"},
    purpose="Purpose.")
prior = card["before"]["decisions"]
first = prior[0] if prior else {}
h.test_result("T16: three prior entries after collapsing", len(prior) == 3, str(prior))
h.test_result("T16: the first entry is the collapsed 636 run",
              first.get("issue") == 636 and first.get("count") == 7 and first.get("date") == "2026-11-20"
              and first.get("first_date") == "2026-11-14", str(first))
lines = [ln for ln in questions.render_card(card) if "#636" in ln]
h.test_result("T16: one rendered line mentions #636 and ends with the count",
              len(lines) == 1 and lines[0].endswith("(decided this way 7 times, latest 2026-11-20)"), str(lines))

# ---- T17: shared risk once per batch ----------------------------------------------------------------------

box = Box()


def risk_card(cid: str, risk: str) -> Dict[str, Any]:
    c = plain_card(box, "review", id=cid, kind="risk", risk=risk)
    c["status"] = "open"
    return c


batch = {"stage": "review", "cards": [risk_card("a", "R text"), risk_card("b", "R text")]}
md = questions.render_md(batch)
h.test_result("T17: the shared risk text appears exactly once", md.count("R text") == 1, md)
h.test_result("T17: it sits under a Shared risk heading naming both cards",
              "## Shared risk" in md and "**Risk for a, b:** R text" in md, md)
h.test_result("T17: each card points back at it",
              md.count("**Risk:** same as the shared risk at the top of this page.") == 2, md)
h.test_result("T17: a card rendered alone shows its risk text",
              "**Risk:** R text" in "\n".join(questions.render_card(batch["cards"][0])))
differ = {"stage": "review", "cards": [risk_card("a", "R one"), risk_card("b", "R two")]}
h.test_result("T17: differing risks make no Shared risk section", "## Shared risk" not in questions.render_md(differ))

# ---- T18: rich risk cards carry impact and reasoning --------------------------------------------------

box = fixture(reply={"groups": []})
go(box)
cards = cards_of(box)
h.test_result("T18: five spec-test cards", sorted(cards) == sorted(IDS), str(sorted(cards)))
h.test_result("T18: every card has a non-empty impact on fix and leave",
              all(o.get("impact") for c in cards.values() for o in c["options"] if o["id"] in ("fix", "leave"))
              and all({"fix", "leave"} <= set(option_ids(c)) for c in cards.values()),
              str({k: [o.get("impact") for o in c["options"]] for k, c in cards.items()}))
h.test_result("T18: every card has reasoning with why_this, would_change_if and relied_on",
              all(isinstance(c.get("reasoning"), dict) and c["reasoning"].get("why_this")
                  and c["reasoning"].get("would_change_if") and c["reasoning"].get("relied_on")
                  for c in cards.values()), str({k: c.get("reasoning") for k, c in cards.items()}))

# ---- T19: triage card fallback ----------------------------------------------------------------------------

box = fixture(ids=["r1-1"], needs_you=[triage_question("r1-1")], reply={"groups": []})
go(box)
card = cards_of(box).get("r1-1") or {}
opts = {o["id"]: o for o in card.get("options", [])}
h.test_result("T19: fix impact starts with the fallback sentence",
              str((opts.get("fix") or {}).get("impact", "")).startswith("You get this finding fixed"), str(opts.get("fix")))
h.test_result("T19: leave impact is the fixed sentence",
              (opts.get("leave") or {}).get("impact") == "You ship with this finding open; it is listed at the merge gate.",
              str(opts.get("leave")))
h.test_result("T19: reasoning.would_change_if is the fixed sentence",
              (card.get("reasoning") or {}).get("would_change_if")
              == "A reviewer shows the finding is wrong, or that fixing it costs more than leaving it.",
              str(card.get("reasoning")))

# ---- T20: card_missing is unchanged for old cards ------------------------------------------------------------

box = Box()
old = plain_card(box, "plan")
h.test_result("T20: an old-shape card with its other parts filled is complete",
              not old.get("covers") and not old.get("reasoning") and questions.card_missing(old) == [],
              str(questions.card_missing(old)))

# ---- T21: a stop during the split re-ask keeps the answers and the findings (adversary 2) ----------------

box = fixture(reply=SAME)
go(box)
questions.apply_reply(box.ctx, "r1-1: split\nr1-2: leave")
_real_ask = review._ask


def _stopping_ask(*args: Any, **kwargs: Any) -> Any:
    raise FlowStop("limit", "usage limit during the split re-ask", resumable=True)


review._ask = _stopping_ask  # type: ignore[assignment]
try:
    review.run(box.ctx)
    stopped = False
except FlowStop:
    stopped = True
finally:
    review._ask = _real_ask  # type: ignore[assignment]
cur = box.flow.data("review").get("current") or {}
cur_triage = cur.get("triage") or {}
h.test_result("T21: the re-ask stop propagates", stopped)
h.test_result("T21: the round is saved with the split pending", cur.get("split_pending") is True, str(cur.get("split_pending")))
h.test_result("T21: r1-2's answer survives the stop",
              [i["finding_id"] for i in cur_triage.get("deferred", [])] == ["r1-2"], str(cur_triage.get("deferred")))
h.test_result("T21: the split findings are still waiting in needs_you",
              sorted(i["finding_id"] for i in cur_triage.get("needs_you", [])) == sorted(FOUR),
              str(cur_triage.get("needs_you")))
res = go(box)
cards = cards_of(box)
h.test_result("T21: resuming re-asks the four findings as separate cards",
              res.kind == "needs_human" and sorted(cards) == sorted(FOUR), "%s %s" % (res.kind, sorted(cards)))
h.test_result("T21: the pending marker is cleared once asked",
              "split_pending" not in (box.flow.data("review").get("current") or {}))

# ---- T22: a model-supplied `split` option on a single finding is dropped (adversary 3) -------------------

q = review._build_question(triage_question("r1-1", ["fix", "split", "leave"])["question"] | {}, finding("r1-1"))
h.test_result("T22: a single-finding card never offers split", "split" not in option_ids(q), str(option_ids(q)))
tri = {"doing_it": [], "deferred": [], "needs_measurement": [],
       "needs_you": [{"finding_id": "r1-1", "question": {}}]}
_real_save = review._save
review._save = lambda flow, cur, phase: None  # type: ignore[assignment]
try:
    stored, split = review._apply_answers(
        box.ctx, {}, tri, {"r1-1": Answer(question_id="r1-1", option_id="split", text="split", source="human")},
        {"r1-1": finding("r1-1")}, {"r1-1": ["r1-1"]})
finally:
    review._save = _real_save  # type: ignore[assignment]
h.test_result("T22: a split answer on a single-finding card is not a split",
              split == [] and "r1-1" in stored and not tri["needs_you"], "%s %s" % (split, stored))

# ---- T23: the split option does not promise every finding comes back to the human (adversary 4) ----------

box = fixture(reply=SAME)
go(box)
merged = cards_of(box).get("r1-1") or {}
split_opt = next((o for o in merged.get("options") or [] if o.get("id") == "split"), {})
h.test_result("T23: the split consequence says a standing rule may settle some",
              "standing rule may settle" in str(split_opt.get("consequence")), str(split_opt.get("consequence")))

# ---- T24: any matcher error means no merge, never a crash (adversary 1) ---------------------------------

box = fixture(reply=SAME)
_real_call = questions.model_call


def _broken_call(*args: Any, **kwargs: Any) -> Any:
    raise KeyError("unknown role: card_matcher")


questions.model_call = _broken_call  # type: ignore[assignment]
try:
    res = go(box)
finally:
    questions.model_call = _real_call  # type: ignore[assignment]
cards = cards_of(box)
h.test_result("T24: a matcher KeyError leaves every finding on its own card",
              res.kind == "needs_human" and sorted(cards) == sorted(IDS), "%s %s" % (res.kind, sorted(cards)))
h.test_result("T24: the journal says the cards could not be grouped", "Could not group the review cards" in box.journal)

# ---- T25: a merged card shows every member's risk and stakes (review fix 1) ------------------------------

from scripts.flow3.steps import review_merge  # noqa: E402


def risk_q(fid: str, risk: str, impact: str) -> Dict[str, Any]:
    return {"id": fid, "question": "Fix %s?" % fid, "context": "ctx", "kind": "risk", "reversible": True,
            "recommended": "fix", "risk": risk, "impact": impact, "themes": [],
            "options": [{"id": "fix", "label": "Fix it", "consequence": "C", "impact": "fixed " + fid},
                        {"id": "leave", "label": "Leave", "consequence": "L", "impact": "open " + fid}],
            "expert_views": [{"expert": "Uncle Bob", "favours": "fix", "why": "w"}]}


m = review_merge.merge_question([(risk_q("r1-1", "risk one", "stakes one"), finding("r1-1"), [SPEC_FILE]),
                                 (risk_q("r1-4", "risk two", "stakes two"), finding("r1-4"), [SPEC_FILE])])
h.test_result("T25: the merged risk names both members' risks",
              "r1-1: risk one" in str(m.get("risk")) and "r1-4: risk two" in str(m.get("risk")), str(m.get("risk")))
h.test_result("T25: the merged stakes name both members' stakes",
              "stakes one" in str(m.get("impact")) and "stakes two" in str(m.get("impact")), str(m.get("impact")))
same = review_merge.merge_question([(risk_q("r1-1", "same risk", "same"), finding("r1-1"), [SPEC_FILE]),
                                    (risk_q("r1-4", "same risk", "same"), finding("r1-4"), [SPEC_FILE])])
h.test_result("T25: an identical risk is shown once, unprefixed", same.get("risk") == "same risk", str(same.get("risk")))

pair = [risk_q("r1-1", "a", "b"), risk_q("r1-4", "a", "b")]
for q, text in zip(pair, ("breaks one", "breaks two")):
    q["options"][0]["risk"] = text
got = review_merge.merge_question([(q, finding(q["id"]), [SPEC_FILE]) for q in pair])["options"][0].get("risk")
h.test_result("T25: a merged option keeps every member's risk", got == "r1-1: breaks one r1-4: breaks two", str(got))

# ---- T26: each option's impact is restated for the whole group (review fix 3) ----------------------------

opts = {o["id"]: o for o in m["options"]}
h.test_result("T26: the fix option's impact names the count and every covered title",
              "2" in str(opts["fix"].get("impact")) and TITLES["r1-1"] in str(opts["fix"].get("impact"))
              and TITLES["r1-4"] in str(opts["fix"].get("impact")), str(opts["fix"].get("impact")))
h.test_result("T26: another option's impact says it applies to all the findings",
              str(opts["leave"].get("impact")).endswith("This applies to all 2 findings."), str(opts["leave"].get("impact")))

# ---- T27: a complete reason with no dissent gets one from a disagreeing view (review fix 6) --------------

q27 = {"recommended": "fix", "expert_views": [{"expert": "Uncle Bob", "favours": "fix", "why": "do it"},
                                              {"expert": "Penny", "favours": "leave", "why": "too costly"}]}
r27 = review._reason(reasoned(""), q27)
h.test_result("T27: an empty dissent is filled from the disagreeing expert",
              r27.get("dissent") == "Penny favours leave: too costly" and r27.get("why_this") == "because", str(r27))
h.test_result("T27: a given dissent is kept", review._reason(reasoned("mine"), q27).get("dissent") == "mine")

# ---- T28: an epic ruling never answers a merged card (D10, review fix 2a) --------------------------------

box = fixture(reply=SAME)
go(box)
ledger_before = len(principles.read_decisions(box.ctx.repo))
ruling = Answer(question_id="r1-1", option_id="fix", text="Fix it", source="epic", ruling_id="R1")
questions._apply_epic_locked(box.ctx, {"r1-1": (ruling, None)}, 1, "", None, None, {}, {})
merged = cards_of(box, only_open=False).get("r1-1") or {}
h.test_result("T28: the merged card stays open after a matching ruling", merged.get("status") == "open", str(merged.get("status")))
h.test_result("T28: no ledger row and no decision file for it",
              len(principles.read_decisions(box.ctx.repo)) == ledger_before
              and not (box.flow.path / "decisions" / "r1-1.json").exists())

# ---- T29: resolve never consults the epic for a merged card (D10, review fix 2b) ------------------------

consulted: List[str] = []


class _AnsweringEpic:
    @staticmethod
    def consult(ctx: Any, q: Dict[str, Any]) -> Any:
        consulted.append(str(q.get("id")))
        return Answer(str(q["id"]), "a", "Name A", "epic", ruling_id="R9"), None, 1


_real_epic = questions._epic
questions._epic = lambda: _AnsweringEpic  # type: ignore[assignment]
try:
    box = Box()
    script([])
    auto, human = questions.resolve(box.ctx, "review", [dict(merged_q, kind="behaviour")])
finally:
    questions._epic = _real_epic  # type: ignore[assignment]
h.test_result("T29: an answering epic still leaves the merged card for the human",
              auto == {} and len(human) == 1 and "d1" not in consulted, repr((auto, human, consulted)))

# ---- T30: a split reply is no epic ruling and no ledger row (D10, review fixes 2c and 7) ----------------

noted: List[str] = []


class _NotingEpic:
    @staticmethod
    def note_answer(ctx: Any, card: Dict[str, Any], answer: Any, batch_id: str) -> None:
        noted.append(str(card.get("id")))

    @staticmethod
    def consult(ctx: Any, q: Dict[str, Any]) -> Any:
        return None, None, 0


box = fixture(reply=SAME)
go(box)
ledger_before = len(principles.read_decisions(box.ctx.repo))
questions._epic = lambda: _NotingEpic  # type: ignore[assignment]
try:
    questions.apply_reply(box.ctx, "r1-1: split\nr1-2: leave")
finally:
    questions._epic = _real_epic  # type: ignore[assignment]
h.test_result("T30: only the real answer is noted for the epic", noted == ["r1-2"], str(noted))
h.test_result("T30: the split writes no decision file", not (box.flow.path / "decisions" / "r1-1.json").exists())
h.test_result("T30: only the real answer adds a ledger row",
              len(principles.read_decisions(box.ctx.repo)) == ledger_before + 1)
go(box)
cur = box.flow.data("review").get("current") or {}
h.test_result("T30: the round keeps the split card's covered ids",
              (cur.get("split_groups") or {}).get("r1-1") == FOUR, str(cur.get("split_groups")))

# ---- T31: file sets that overlap may merge; disjoint ones may not (#1118) --------------------------------

ka = review_merge.structure_key(risk_q("r1-1", "r", "i"), ["src/a.py", "src/b.py"])
kb = review_merge.structure_key(risk_q("r1-4", "r", "i"), ["src/b.py"])
kc = review_merge.structure_key(risk_q("r1-5", "r", "i"), ["src/c.py"])
kd = review_merge.structure_key(dict(risk_q("r1-6", "r", "i"), recommended="leave"), ["src/a.py"])
h.test_result("T31: overlapping file sets are compatible", review_merge.compatible([ka, kb]))
h.test_result("T31: disjoint file sets are not", not review_merge.compatible([kb, kc]))
h.test_result("T31: a different recommendation is not, even on the same file", not review_merge.compatible([ka, kd]))
acc, rej = review_merge.check_groups([["r1-1", "r1-4"], ["r1-5", "r1-6"]], ["r1-1", "r1-4", "r1-5", "r1-6"],
                                     {"r1-1": ka, "r1-4": kb, "r1-5": kc, "r1-6": kd}, {"r1-1", "r1-4", "r1-5", "r1-6"})
h.test_result("T31: check_groups accepts the overlapping pair and rejects the mismatched one",
              acc.get("r1-1") == ["r1-1", "r1-4"] and rej == [["r1-5", "r1-6"]], repr((acc, rej)))

# ---- T32: deferral cards on one defect become one card without the matcher (#1118) ----------------------

dup = [finding("r1-1"), dict(finding("r1-4"), title=finding("r1-1")["title"])]
for x in dup:
    x.update(file=SPEC_FILE, severity="medium")
tri32: Dict[str, Any] = {"doing_it": [], "needs_you": [], "needs_measurement": [], "gut_check": "",
                         "deferred": [{"finding_id": "r1-1", "reason": "later", "kind": "beyond_ticket"},
                                      {"finding_id": "r1-4", "reason": "later", "kind": "beyond_ticket"}]}
review._deferral_cards(tri32, {str(x["id"]): x for x in dup}, [])
marks = [i["question"].get("defer_group") for i in tri32["needs_you"]]
h.test_result("T32: both deferrals become cards marked as one group, and nothing stays deferred",
              marks == ["r1-1", "r1-1"] and tri32["deferred"] == [], repr(tri32))
built32 = [(review._build_question(i, x), x, [SPEC_FILE]) for i, x in zip(tri32["needs_you"], dup)]
qs32, groups32 = review_merge.group(None, 1, built32)  # type: ignore[arg-type]  # no matcher call is made
h.test_result("T32: one merged card covers both ids and carries no grouping mark",
              groups32 == {"r1-1": ["r1-1", "r1-4"]} and len(qs32) == 1 and qs32[0].get("must_ask")
              and [c["finding_id"] for c in qs32[0]["covers"]] == ["r1-1", "r1-4"] and "defer_group" not in qs32[0],
              repr(qs32))

heal._sleep, runner._sleep = _REAL_SLEEPS

# ---- T33: a repeat's card names the earlier finding, so its answer can be reused (#1118) ------------------
_f33 = {"id": "r1-1", "title": "Retry loop never stops", "lens": "Rachel", "file": "src/mod.py", "detail": "d",
        "severity": "medium", "repeat_of": "r0-1"}
_q33 = review._build_question({"question": {"repeat_of": "stale"}}, _f33)
_q33b = review._build_question({"question": {"repeat_of": "stale"}}, {**_f33, "repeat_of": None})
h.test_result("T33: the card carries the finding's repeat_of, and a model-supplied one is dropped",
              _q33.get("repeat_of") == "r0-1" and "repeat_of" not in _q33b, "%r / %r" % (_q33.get("repeat_of"), _q33b.get("repeat_of")))

h.summarize_and_exit()
