#!/usr/bin/env python3
"""
Tests for the review stage's rebuttal round. No real model is called: the fake claude binary answers.
Stance calls are labelled "stances:<seat>", rebuttal calls "rebuttal:<seat>" (as in the plan stage).
"""

import dataclasses
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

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

from scripts.flow3 import consensus, context, heal, questions, repoconfig, retry, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import common, review, review_merge  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 review rebuttal round")
Doc = Dict[str, Any]
_COUNTER = [0]

BOB, RACHEL, CARL = "Uncle Bob", "Rachel", "Contrarian Carl"
SEATS = [BOB, RACHEL, CARL]


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A sandbox repo and a flow whose review round has its findings and promoted reviewers already."""

    def __init__(self, stances: bool = True, fids: Optional[List[str]] = None,
                 promoted: Optional[List[str]] = None) -> None:
        _COUNTER[0] += 1
        n = _COUNTER[0]
        self.fids = fids or ["r0-1"]
        origin = TMP / ("o%d.git" % n)
        clone = TMP / ("c%d" % n)
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
        sh(["git", "config", "user.name", "t"], clone)
        sh(["git", "config", "user.email", "t@example.invalid"], clone)
        (clone / ".claude").mkdir()
        (clone / ".claude" / "flow.yaml").write_text(
            "provider: local\ncheck: {full: 'true'}\n" + ("questions: {panel_stances: true}\n" if stances else ""))
        (clone / "README.md").write_text("hi\n")
        sh(["git", "add", "-A"], clone)
        sh(["git", "commit", "-q", "-m", "init"], clone)
        sh(["git", "push", "-q", "origin", "main"], clone)
        base = sh(["git", "rev-parse", "HEAD"], clone)
        (clone / "src").mkdir()
        (clone / "src" / "a.py").write_text("x = 1\n")
        sh(["git", "add", "-A"], clone)
        sh(["git", "commit", "-q", "-m", "work"], clone)
        head = sh(["git", "rev-parse", "HEAD"], clone)
        issues = origin / "flow3" / "issues"
        issues.mkdir(parents=True)
        (issues / ("%d.md" % n)).write_text("# Review ticket\n\nBody.\n")
        self.flow = FlowDir.create(repoconfig.repo_name(clone), n, "Review ticket", clone)
        self.flow.set("worktree", str(clone))
        self.flow.set_data("worktree", {"base_sha": base})
        self.flow.set_data("plan", {"plan": {"goal": "Add the a module.", "non_goals": []}})
        findings = [finding(i) for i in self.fids]
        seats = promoted or [BOB, RACHEL, CARL + review.CARL_AFTER_SUFFIX]
        self.flow.set_data("review", {"rounds": [], "phase": "promoted", "current": {
            "round": 0, "from": base, "to": head, "sweep": {BOB: [{"note": "n"}]}, "findings": findings,
            "promoted": seats}})
        self.ctx = context.build(self.flow)


def finding(fid: str) -> Doc:
    return {"id": fid, "lens": BOB, "file": "src/a.py", "line": 1, "severity": "high", "title": "T-" + fid,
            "detail": "d", "suggestion": "s"}


def question(fid: str) -> Doc:
    return {"finding_id": fid, "question": {
        "id": fid, "question": "Should %s be fixed?" % fid, "context": "Found in src/a.py by a reviewer.",
        "options": [{"id": "fix", "label": "Fix it", "consequence": "The code changes"},
                    {"id": "leave", "label": "Leave as-is", "consequence": "The defect stays"}],
        "recommended": "fix", "kind": "behaviour", "reversible": True,
        "recommendation_reason": {"why_this": "TRIAGE-RECOMMENDS-MARK", "would_change_if": "TRIAGE-CHANGE-MARK",
                                  "relied_on": [{"expert": BOB, "part": "argument", "option": "fix"}]}}}


def base_calls(box: Box) -> List[Doc]:
    return [{"role": "verifier", "output": {"verdicts": [
                {"finding_id": i, "verdict": "confirmed", "evidence": "seen"} for i in box.fids]}},
            {"role": "triage", "output": {"doing_it": [], "needs_you": [question(i) for i in box.fids],
                                          "needs_measurement": [], "deferred": []}}]


def tag(name: str) -> str:
    return name.split()[-1].upper()


def other(option: str) -> str:
    return "leave" if option == "fix" else "fix"


def stance(name: str, favs: Dict[str, str]) -> Doc:
    return {"role": "review_stances", "label": "stances:" + name, "output": {"stances": [
        {"question_id": q, "favours": f, "why": "SWHY-%s-%s" % (tag(name), q),
         "criticisms": [{"option": other(f), "problem": "SCRIT-%s-%s" % (tag(name), q)}]}
        for q, f in favs.items()]}}


def position(name: str, qid: str, favours: str) -> Doc:
    return {"question_id": qid, "favours": favours, "why": "RWHY-%s-%s" % (tag(name), qid),
            "criticisms": [{"option": other(favours), "problem": "RCRIT-%s-%s" % (tag(name), qid)}],
            "reply": "RREPLY-%s-%s" % (tag(name), qid)}


def withdraw(name: str, qid: str, why: Optional[str] = None) -> Doc:
    return {"question_id": qid, "favours": "", "why": "WITHDRAW-%s" % tag(name) if why is None else why,
            "criticisms": []}


def rebut(name: str, *positions: Doc) -> Doc:
    return {"role": "review_rebuttal", "label": "rebuttal:" + name, "output": {"positions": list(positions)}}


def failed(role: str, name: str) -> Doc:
    prefix = "stances:" if role == "review_stances" else "rebuttal:"
    return {"role": role, "label": prefix + name, "mode": "api_error"}


def split_stances(qid: str = "r0-1") -> List[Doc]:
    return [stance(BOB, {qid: "fix"}), stance(RACHEL, {qid: "fix"}), stance(CARL, {qid: "leave"})]


def holds(qid: str = "r0-1") -> List[Doc]:
    return [rebut(BOB, position(BOB, qid, "fix")), rebut(RACHEL, position(RACHEL, qid, "fix")),
            rebut(CARL, position(CARL, qid, "leave"))]


def script(calls: List[Doc]) -> None:
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def calls_of(role: str) -> List[Doc]:
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if r["role"] == role]


def run(box: Box, extra: List[Doc]) -> Any:
    script(base_calls(box) + extra)
    return review.run(box.ctx)


def cards(box: Box) -> Dict[str, Doc]:
    return {c["id"]: c for c in (questions.open_batch(box.flow) or {}).get("cards") or []}


def views(card: Doc) -> Dict[str, Doc]:
    return {e["who"]: e for e in card.get("experts") or []}


def render(card: Doc) -> str:
    return questions.render_md({"stage": "review", "cards": [card], "auto": {}})


def journal(box: Box) -> str:
    p = box.flow.path / "journal.md"
    return p.read_text() if p.exists() else ""


def current(box: Box) -> Doc:
    return box.flow.data("review")["current"]


def reask(box: Box, mutate: Optional[Callable[[Doc], None]] = None) -> Any:
    """The state a split reply leaves behind: the pending findings are to be asked again."""
    data = box.flow.data("review")
    cur = data["current"]
    cur["split_pending"] = True
    cur["groups"] = {i: [i] for i in box.fids}
    if mutate:
        mutate(cur)
    box.flow.set_data("review", data)
    script([])
    return review.run(box.ctx)


def section(name: str, fn: Callable[[], None]) -> None:
    """One behaviour; an exception is that behaviour's failure and does not stop the others."""
    try:
        fn()
    except Exception:  # noqa: BLE001 - reported as a failure
        h.test_result("%s: ran without an error" % name, False, traceback.format_exc()[-2000:])


def t1() -> None:
    box = Box(stances=False)
    res = run(box, split_stances() + holds())
    h.test_result("T1: flag off makes no review_rebuttal call, saves no rebuttal key and journals no round",
                  res.kind == "needs_human" and not calls_of("review_rebuttal") and "rebuttal" not in current(box)
                  and "Review rebuttal round" not in journal(box), journal(box)[-600:])


def t2() -> None:
    box = Box(fids=["r0-1", "r0-2"])
    run(box, [stance(n, {"r0-1": "fix", "r0-2": "leave"}) for n in SEATS])
    rb = current(box).get("rebuttal") or {}
    h.test_result("T2: unanimous questions make no call and the state is complete with an empty split",
                  not calls_of("review_rebuttal") and rb.get("done") is True and rb.get("split") == [], repr(rb))
    h.test_result("T2: the journal says there was no split question and no card has panel",
                  "Review rebuttal round 0: no split question; no call made." in journal(box)
                  and len(cards(box)) == 2 and not any(c.get("panel") for c in cards(box).values()),
                  journal(box)[-600:])


def t3() -> None:
    box = Box()
    run(box, [stance(n, {"r0-1": "leave"}) for n in SEATS])
    md = render(cards(box)["r0-1"])
    h.test_result("T3: a panel unanimous against the recommendation gets no rebuttal and shows the mismatch",
                  not calls_of("review_rebuttal") and (current(box).get("rebuttal") or {}).get("split") == []
                  and "**Panel vs recommendation:** The panel favours `leave`; the recommendation is `fix`." in md, md)


def t4() -> None:
    box = Box(fids=["r0-1", "r0-2"])
    both = [stance(BOB, {"r0-1": "fix", "r0-2": "fix"}), stance(RACHEL, {"r0-1": "fix", "r0-2": "fix"}),
            stance(CARL, {"r0-1": "leave", "r0-2": "fix"})]
    run(box, both + holds())
    calls = calls_of("review_rebuttal")
    h.test_result("T4: exactly one review_rebuttal call per seat with a live view on the split question",
                  sorted(c["label"] for c in calls) == sorted("rebuttal:" + n for n in SEATS),
                  repr([c["label"] for c in calls]))
    prompts = {c["label"].split(":", 1)[1]: c["prompt"] for c in calls}
    others_ok = all(("SWHY-%s-r0-1" % tag(o)) in prompts.get(n, "") and ("SCRIT-%s-r0-1" % tag(o)) in prompts.get(n, "")
                    for n in SEATS for o in SEATS if o != n)
    h.test_result("T4: each prompt holds the other seats' stances and criticisms", bool(prompts) and others_ok,
                  next(iter(prompts.values()), "")[-1500:])
    h.test_result("T4: no prompt holds the triage recommendation",
                  bool(prompts) and not any("TRIAGE-RECOMMENDS-MARK" in p or "TRIAGE-CHANGE-MARK" in p
                                            or '"recommended"' in p for p in prompts.values()))


def t5_t12() -> None:
    box = Box()
    run(box, split_stances() + [rebut(BOB, position(BOB, "r0-1", "fix")),
                                rebut(RACHEL, position(RACHEL, "r0-1", "fix")),
                                rebut(CARL, position(CARL, "r0-1", "fix"))])
    card = cards(box)["r0-1"]
    carl = views(card).get(CARL) or {}
    h.test_result("T5: a seat that moves is shown as moved, with was, favours and origin",
                  carl.get("stance") == "moved" and carl.get("was") == "leave" and carl.get("favours") == "fix"
                  and carl.get("origin") == "stance", repr(carl))
    line = next((ln for ln in journal(box).splitlines() if ln.startswith("Review rebuttal round 0:")), "")
    h.test_result("T5: the journal summary names the move", "moved:" in line and CARL in line.split("moved:")[-1], line)
    seats = questions.consensus_seats({"options": card["options"],
                                       "expert_views": [dict(e, expert=e["who"]) for e in card["experts"]]})
    ev = consensus.evaluate("review", card, card, seats, False, False)
    h.test_result("T12: a split made unanimous by the rebuttal is blocked from consensus and shows no marker",
                  card.get("panel") is True and ev.blocked == "rebuttal_round" and not card.get("consensus")
                  and "Panel agrees" not in render(card), repr((card.get("panel"), ev.blocked)))


def t6() -> None:
    box = Box()
    run(box, split_stances() + holds()[:2] + [failed("review_rebuttal", CARL)])
    card = cards(box)["r0-1"]
    carl = views(card).get(CARL) or {}
    live = [v.get("who") for v in questions.live_views({"expert_views": card["experts"]})]
    h.test_result("T6: a failed rebuttal call keeps the stance favours and why, marked absent with call, and live",
                  carl.get("favours") == "leave" and carl.get("why") == "SWHY-CARL-r0-1"
                  and carl.get("stance") == "absent" and carl.get("absent_reason") == "call" and CARL in live,
                  repr(carl))


def t7() -> None:
    box = Box()
    run(box, [stance(BOB, {"r0-1": "fix"}), failed("review_stances", RACHEL), stance(CARL, {"r0-1": "leave"}),
              holds()[0], holds()[2]])
    labels = sorted(c["label"] for c in calls_of("review_rebuttal"))
    rachel = views(cards(box)["r0-1"]).get(RACHEL) or {}
    h.test_result("T7: a no_stance seat gets no rebuttal call and stays no_stance",
                  labels == sorted(["rebuttal:" + BOB, "rebuttal:" + CARL]) and rachel.get("stance") == "no_stance",
                  repr((labels, rachel)))


WITHDRAW_CALLS = [rebut(BOB, position(BOB, "r0-1", "fix")), rebut(RACHEL, position(RACHEL, "r0-1", "fix")),
                  rebut(CARL, withdraw(CARL, "r0-1"))]


def check_withdrawn(when: str, box: Box) -> None:
    card = cards(box)["r0-1"]
    carl = views(card).get(CARL) or {}
    live = [v.get("who") for v in questions.live_views({"expert_views": card["experts"]})]
    h.test_result("T8 (%s): the withdrawal is on the card and is not live" % when,
                  carl.get("stance") == "no_stance" and carl.get("absent_reason") == "withdrawn"
                  and carl.get("was") == "leave" and carl.get("why") == "WITHDRAW-CARL" and CARL not in live,
                  repr(carl))
    md = render(card)
    h.test_result("T8 (%s): the card and its round summary report the withdrawal and the holder" % when,
                  "%s withdrew (earlier favoured `leave`): WITHDRAW-CARL" % CARL in md
                  and "%s withdrew from `leave`" % CARL in md and "%s holds `fix`" % BOB in md, md)


def t8() -> None:
    box = Box()
    run(box, split_stances() + WITHDRAW_CALLS)
    check_withdrawn("first build", box)
    reask(box)
    check_withdrawn("split re-ask", box)
    h.test_result("T8: the split re-ask makes no rebuttal call", not calls_of("review_rebuttal"))


def t8_repair() -> None:
    box = Box()
    real = questions.card_missing
    first: List[Doc] = []

    def incomplete_first(card: Doc, owner: Any = None) -> List[str]:
        if not first:
            first.append(card)
        return ["why"] if card is first[0] else real(card, owner)

    questions.card_missing = incomplete_first  # type: ignore[assignment]
    try:
        run(box, split_stances() + WITHDRAW_CALLS)
    finally:
        questions.card_missing = real  # type: ignore[assignment]
    check_withdrawn("forced repair", box)


def t9() -> None:
    box = Box(fids=["r0-1", "r0-2"])
    favs = {"r0-1": "fix", "r0-2": "fix"}
    own_only = position(BOB, "r0-2", "fix")
    own_only["criticisms"] = [{"option": "fix", "problem": "AGAINST-OWN"}]
    unknown_option = dict(position(BOB, "r0-1", "fix"), favours="zzz")
    run(box, [stance(BOB, favs), stance(RACHEL, favs), stance(CARL, {"r0-1": "leave", "r0-2": "leave"}),
              rebut(BOB, unknown_option, own_only),
              rebut(RACHEL, position(RACHEL, "r0-99", "fix")),
              rebut(CARL, withdraw(CARL, "r0-1", why="   "), position(CARL, "r0-2", "leave"))])
    got = cards(box)
    for what, name, qid, fav in (("unknown option", BOB, "r0-1", "fix"), ("only own criticism", BOB, "r0-2", "fix"),
                                 ("unknown question id", RACHEL, "r0-1", "fix"),
                                 ("unanswered question", RACHEL, "r0-2", "fix"),
                                 ("blank withdrawal", CARL, "r0-1", "leave")):
        v = views(got[qid]).get(name) or {}
        h.test_result("T9: %s leaves the seat absent with no-positions and its earlier favour" % what,
                      v.get("stance") == "absent" and v.get("absent_reason") == "no-positions"
                      and v.get("favours") == fav, repr(v))
    jr = journal(box)
    lines = [ln for ln in jr.splitlines() if "dropped" in ln.lower()]
    h.test_result("T9: the dropped positions are journaled for each affected seat",
                  "r0-99" in jr and all(any(n in ln for ln in lines) for n in SEATS), jr[-1500:])


def t10() -> None:
    box = Box()
    os.environ["FLOW3_LIMIT_CEILING_SECS"] = "0"
    try:
        try:
            run(box, split_stances() + holds()[:2]
                + [{"role": "review_rebuttal", "label": "rebuttal:" + CARL, "mode": "limit", "resets_at": 4102444800}])
            stopped: Optional[FlowStop] = None
        except FlowStop as exc:
            stopped = exc
        first = len(calls_of("review_rebuttal"))
        script([holds()[2]])
        res = review.run(box.ctx)
    finally:
        os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)
    labels = [c["label"] for c in calls_of("review_rebuttal")]
    h.test_result("T10: a resumable stop raises, and the resume makes only the stopped seat's call",
                  stopped is not None and stopped.resumable and first == 3 and labels == ["rebuttal:" + CARL]
                  and res.kind == "needs_human", repr((stopped, first, labels)))
    got = views(cards(box)["r0-1"])
    h.test_result("T10: the final views include all three answers",
                  all((got.get(n) or {}).get("why") == "RWHY-%s-r0-1" % tag(n) for n in SEATS), repr(got))


def t10_attempts() -> None:
    box = Box()
    real = heal.call

    def cut_off(ctx: Any, spec: Any, *a: Any, **kw: Any) -> Any:
        if spec.role == "review_rebuttal" and spec.label == "rebuttal:" + CARL:
            raise FlowStop("runner", "cut off", resumable=True)
        return real(ctx, spec, *a, **kw)

    heal.call = cut_off  # type: ignore[assignment]
    stops = 0
    try:
        script(base_calls(box) + split_stances() + holds()[:2])
        for _ in range(retry.MAX_RESUMABLE_ATTEMPTS):
            try:
                review.run(box.ctx)
            except FlowStop:
                stops += 1
    finally:
        heal.call = real  # type: ignore[assignment]
    carl = views(cards(box).get("r0-1") or {}).get(CARL) or {}
    h.test_result("T10: after MAX_RESUMABLE_ATTEMPTS the seat is absent with call",
                  stops == retry.MAX_RESUMABLE_ATTEMPTS - 1 and carl.get("stance") == "absent"
                  and carl.get("absent_reason") == "call", repr((stops, carl)))


def t11_t17() -> None:
    box = Box()
    run(box, split_stances() + holds())
    card = cards(box)["r0-1"]
    reasoning = card.get("reasoning") or {}
    h.test_result("T11: a surviving split gives a complete panel card that keeps triage's recommendation",
                  card.get("panel") is True and bool(card.get("outcome")) and bool(card.get("open_point"))
                  and bool(reasoning.get("dissent")) and card.get("recommended") == "fix"
                  and questions.card_missing(card) == [], repr((card.get("panel"), card.get("outcome"), reasoning)))
    questions.apply_reply(box.ctx, "r0-1: fix")
    script([])
    review.run(box.ctx)
    saved = box.flow.data("review")["rounds"][0].get("rebuttal") or {}
    h.test_result("T17: rounds[0]['rebuttal'] is saved", saved.get("split") == ["r0-1"] and saved.get("done") is True,
                  repr(saved))
    record = next(iter((box.flow.path / "steps").glob("*-review.md"))).read_text()
    part = record.split("## Round 0: rebuttal")[1].split("\n## ")[0].lower() if "## Round 0: rebuttal" in record else ""
    h.test_result("T17: the report has a rebuttal section with split, call and withdrawn counts",
                  "1 split, 0 unanimous" in part and "3 call(s) made" in part and "withdrawn: none" in part,
                  part or record[-1500:])


def t13() -> None:
    box = Box(fids=["r0-1", "r0-2"])
    items = [(review._build_question(question(i), finding(i)), finding(i), ["src/a.py"]) for i in box.fids]
    items[0][0]["panel"] = True
    script([{"role": "card_matcher", "output": {"groups": [{"finding_ids": ["r0-1", "r0-2"]}]}}])
    qs, groups = review_merge.group(box.ctx, 0, items)
    h.test_result("T13: a rebuttal card stays on its own card",
                  groups == {"r0-1": ["r0-1"], "r0-2": ["r0-2"]} and len(qs) == 2, repr(groups))


def t14() -> None:
    # r0-2 and r0-3 start on one merged card; r0-1 is split by the panel and has its own.
    box = Box(fids=["r0-1", "r0-2", "r0-3"])
    stances = [stance(n, {"r0-1": "leave" if n == CARL else "fix", "r0-2": "fix", "r0-3": "fix"}) for n in SEATS]
    run(box, stances + holds() + [{"role": "card_matcher",
                                   "output": {"groups": [{"finding_ids": ["r0-2", "r0-3"]}]}}])
    before = cards(box)["r0-1"]["experts"]
    merged = sorted(cards(box))
    reask(box)
    after = cards(box)
    h.test_result("T14: a split re-ask reuses the saved rebuttal views with no new review_rebuttal call",
                  merged == ["r0-1", "r0-2"] and sorted(after) == box.fids and not calls_of("review_rebuttal")
                  and after["r0-1"].get("panel") is True and after["r0-1"]["experts"] == before
                  and all(e.get("stance") == "hold" for e in before), repr((merged, sorted(after), before)))


def t15() -> None:
    box = Box()
    run(box, split_stances() + holds())
    had_panel = cards(box)["r0-1"].get("panel")

    def change(cur: Doc) -> None:
        cur["triage"]["needs_you"][0]["question"]["options"][0]["consequence"] = "The code changes and data moves"

    reask(box, change)
    card = cards(box)["r0-1"]
    got = views(card)
    h.test_result("T15: a stale rebuttal answer is not applied: stance-pass views only and no panel",
                  had_panel is True and not card.get("panel")
                  and all((got.get(n) or {}).get("why") == "SWHY-%s-r0-1" % tag(n)
                          and not (got.get(n) or {}).get("stance") for n in SEATS), repr((had_panel, got)))


PLAN_NO_ANSWERS = ('No rebuttal answers were recorded for this question; see the plan report\'s "Rebuttal rounds" '
                   'section for why.')


def t16() -> None:
    box = Box()
    run(box, split_stances() + [failed("review_rebuttal", n) for n in SEATS])
    card = cards(box)["r0-1"]
    md = render(card)
    h.test_result("T16: a review rebuttal card's summary does not mention the plan report",
                  card.get("panel") is True and "No rebuttal answers were recorded" in md
                  and "plan report" not in md, md)
    plan_card = dict(card, ticket=dict(card["ticket"], stage="plan"))
    plan_md = questions.render_md({"stage": "plan", "cards": [plan_card], "auto": {}})
    h.test_result("T16: a plan card's summary text is unchanged", PLAN_NO_ANSWERS in plan_md, plan_md)


def t18() -> None:
    def split(*vs: Doc) -> bool:
        return questions.stance_split({"options": [{"id": "fix"}, {"id": "leave"}], "recommended": "fix",
                                       "expert_views": [dict(v, expert="E%d" % i, why="w") for i, v in enumerate(vs)]})

    fix, leave = {"favours": "fix"}, {"favours": "leave"}
    h.test_result("T18: fewer than two live views is not a split", split() is False and split(leave) is False)
    h.test_result("T18: two live views on one option is not a split, even against the recommendation",
                  split(fix, fix) is False and split(leave, leave) is False)
    h.test_result("T18: two live views on different options is a split", split(fix, leave) is True)
    h.test_result("T18: a live view naming a non-option is a split",
                  split({"favours": "zzz"}, {"favours": "zzz"}) is True)
    h.test_result("T18: no_stance and absent views without favours do not count",
                  split(fix, {"favours": "", "stance": "no_stance"}) is False
                  and split(fix, {"favours": "", "stance": "absent"}) is False)


def t19() -> None:
    box = Box(promoted=[BOB, CARL + review.CARL_AFTER_SUFFIX])
    run(box, [stance(BOB, {"r0-1": "fix"}), stance(CARL, {"r0-1": "leave"}),
              rebut(BOB, withdraw(BOB, "r0-1")), rebut(CARL, withdraw(CARL, "r0-1"))])
    card = cards(box)["r0-1"]
    reasoning = card.get("reasoning") or {}
    why = str(reasoning.get("why_this") or "").lower()
    relied = reasoning.get("relied_on") or []
    h.test_result("T19: all withdrawn still builds a complete panel card",
                  card.get("panel") is True and questions.card_missing(card) == [], repr(card))
    h.test_result("T19: the reasoning says every expert withdrew and the recommendation is triage's",
                  "withdr" in why and "triage" in why and len(relied) == 1 and relied[0].get("part") == "argument"
                  and relied[0].get("option") == "" and relied[0].get("expert") in (BOB, CARL), repr(reasoning))
    outcome = str(card.get("outcome") or "")
    h.test_result("T19: the outcome names both withdrawals, with no open point or dissent",
                  BOB in outcome and CARL in outcome and not card.get("open_point") and not reasoning.get("dissent"),
                  repr((outcome, card.get("open_point"), reasoning.get("dissent"))))
    md = render(card)
    h.test_result("T19: the round summary lists both withdrawals",
                  "%s withdrew from `fix`" % BOB in md and "%s withdrew from `leave`" % CARL in md
                  and "No rebuttal answers were recorded" not in md, md)


def t20() -> None:
    options = [{"id": "fix", "label": "Fix", "consequence": "x"}, {"id": "leave", "label": "Leave", "consequence": "y"}]
    stance_pass = [{"expert": "A", "favours": "leave", "why": "SA", "origin": "stance", "needs_human": "ASK"},
                   {"expert": "B", "favours": "fix", "why": "SB", "origin": "stance"}]
    supplied = [{"expert": "A", "favours": "", "why": "GONE", "was": "leave", "stance": "no_stance",
                 "absent_reason": "withdrawn"},
                {"expert": "B", "favours": "", "why": "PLAIN", "stance": "no_stance", "absent_reason": "no-positions"}]
    card = {"id": "q", "options": options, "panel": True, "expert_views": supplied}
    a, b = questions.reattach_stance_views(card, stance_pass)["expert_views"]
    h.test_result("T20: on a panel card a withdrawal is kept with origin and needs_human",
                  a.get("absent_reason") == "withdrawn" and a.get("why") == "GONE" and a.get("origin") == "stance"
                  and a.get("needs_human") == "ASK", repr(a))
    h.test_result("T20: a plain no_stance view is replaced by the stance view",
                  b.get("why") == "SB" and b.get("favours") == "fix", repr(b))
    a2 = questions.reattach_stance_views(dict(card, panel=False), stance_pass)["expert_views"][0]
    h.test_result("T20: without panel the withdrawal is replaced too",
                  a2.get("why") == "SA" and a2.get("favours") == "leave", repr(a2))


def t21() -> None:
    mixed = [{"who": "Mo", "stance": "moved", "was": "leave", "favours": "fix"},
             {"who": "Hal", "stance": "hold", "favours": "fix"},
             {"who": "Wes", "stance": "no_stance", "absent_reason": "withdrawn", "was": "leave", "favours": ""},
             {"who": "Abe", "stance": "absent", "favours": "leave"}]
    text = questions._round_summary(mixed, "review")
    h.test_result("T21: the summary lists the mover, holder, withdrawal and absentee",
                  all(s in text for s in ("Mo moved from `leave` to `fix`", "Hal holds `fix`",
                                          "Wes withdrew from `leave`", "Abe did not answer the round")), text)
    none = questions._round_summary([mixed[3]], "review")
    h.test_result("T21: only absent experts give the no-answers text pointing to the card's lines and journal.md",
                  "No rebuttal answers were recorded" in none and "listed below" in none and "journal.md" in none
                  and "review report" not in none and "plan report" not in none, none)


def t22_all_move() -> None:
    # Every seat ends on `leave` (Bob and Rachel move, Carl holds) while `fix` is recommended: no backer.
    box = Box()
    run(box, split_stances() + [rebut(BOB, position(BOB, "r0-1", "leave")),
                                rebut(RACHEL, position(RACHEL, "r0-1", "leave")),
                                rebut(CARL, position(CARL, "r0-1", "leave"))])
    card = cards(box)["r0-1"]
    r = card.get("reasoning") or {}
    relied = r.get("relied_on") or []
    h.test_result("T22: all seats on the other option give the outcome from the recommended option's consequence",
                  card.get("panel") is True and card.get("outcome") == "The code changes", repr(card.get("outcome")))
    why = str(r.get("why_this") or "")
    h.test_result("T22: with no backer the reason says so and keeps triage's recommendation",
                  "No expert backs `fix`" in why and "TRIAGE-RECOMMENDS-MARK" in why, repr(why))
    h.test_result("T22: the only reliance is the opposing criticism of `fix`, from the first mover",
                  len(relied) == 1 and relied[0].get("expert") == BOB and relied[0].get("part") == "criticism"
                  and relied[0].get("option") == "fix", repr(relied))
    h.test_result("T22: the dissent is the first mover's view, after reading the others",
                  str(r.get("dissent") or "").startswith("%s favours `leave` after reading the others: RWHY-BOB-r0-1"
                                                         % BOB), repr(r.get("dissent")))
    h.test_result("T22: one option still held, so no open point, and the card is complete",
                  not card.get("open_point") and questions.card_missing(card) == [], repr(card.get("open_point")))


def t22_backer_failed() -> None:
    # Bob is the only expert backing `fix`, and his rebuttal call fails: his earlier view is the backer.
    box = Box()
    run(box, [stance(BOB, {"r0-1": "fix"}), stance(RACHEL, {"r0-1": "leave"}), stance(CARL, {"r0-1": "leave"}),
              failed("review_rebuttal", BOB), rebut(RACHEL, position(RACHEL, "r0-1", "leave")),
              rebut(CARL, position(CARL, "r0-1", "leave"))])
    card = cards(box)["r0-1"]
    r = card.get("reasoning") or {}
    relied = r.get("relied_on") or []
    why = str(r.get("why_this") or "")
    h.test_result("T22: a backer whose call failed is worded as one the round did not test",
                  why.startswith("%s favoured `fix` before the round and did not answer it (their earlier view stands): "
                                 "SWHY-BOB-r0-1" % BOB), repr(why))
    h.test_result("T22: the reliance is the failed backer's argument for `fix`, and the outcome is `fix`'s consequence",
                  relied == [{"expert": BOB, "part": "argument", "option": "fix"}] and card.get("outcome") == "The code changes",
                  repr((relied, card.get("outcome"))))
    h.test_result("T22: the dissent is the opposing holder's view, after reading the others",
                  str(r.get("dissent") or "").startswith("%s favours `leave` after reading the others: RWHY-RACHEL-r0-1"
                                                         % RACHEL), repr(r.get("dissent")))
    h.test_result("T22: the failed backer's card is complete", questions.card_missing(card) == [], repr(card))


def t22_no_stance_and_withdrawn() -> None:
    # Rachel's stance call failed (no_stance, never asked); Bob and Carl withdraw. Not every seat withdrew.
    box = Box()
    run(box, [stance(BOB, {"r0-1": "fix"}), failed("review_stances", RACHEL), stance(CARL, {"r0-1": "leave"}),
              rebut(BOB, withdraw(BOB, "r0-1")), rebut(CARL, withdraw(CARL, "r0-1"))])
    card = cards(box)["r0-1"]
    r = card.get("reasoning") or {}
    relied = r.get("relied_on") or []
    h.test_result("T22: a no-stance seat does not stop the withdrawals from being named",
                  card.get("panel") is True and card.get("outcome") == "Every expert who gave a view withdrew: %s, %s. "
                  "The code changes" % (BOB, CARL), repr(card.get("outcome")))
    why = str(r.get("why_this") or "")
    h.test_result("T22: the reason says every expert who gave a view withdrew, and keeps triage's recommendation",
                  "Every expert who gave a view withdrew it in the rebuttal round" in why and "TRIAGE-RECOMMENDS-MARK" in why
                  and "`fix` is triage's own recommendation" in why, repr(why))
    h.test_result("T22: the cited argument is the first withdrawn expert's, with no option, and no dissent",
                  len(relied) == 1 and relied[0].get("expert") == BOB and relied[0].get("part") == "argument"
                  and relied[0].get("option") == "" and not r.get("dissent") and not card.get("open_point"), repr(relied))


def t22_no_view() -> None:
    # Called directly: no expert view survives on the card (a no-stance seat that was never asked).
    q = {"id": "r0-1", "recommended": "fix",
         "options": [{"id": "fix", "consequence": "The code changes"}, {"id": "leave", "consequence": "The defect stays"}],
         "recommendation_reason": {"why_this": "TRIAGE-RECOMMENDS-MARK"},
         "expert_views": [{"expert": BOB, "favours": "", "why": "", "stance": "no_stance",
                           "absent_reason": "no-positions"}]}
    reason = review._panel_reason(q)
    why = str(reason["recommendation_reason"].get("why_this") or "")
    h.test_result("T22: with no view surviving, the outcome says so and takes the recommended consequence",
                  reason["outcome"].startswith("No expert's view survived on this card's options.")
                  and reason["outcome"].endswith("The code changes"), repr(reason["outcome"]))
    h.test_result("T22: with no view surviving, the reason says no expert backs the recommendation",
                  "No expert's view on this card's options survived the rebuttal round" in why
                  and "`fix`" in why and "TRIAGE-RECOMMENDS-MARK" in why, repr(why))


def t23_summary_counts() -> None:
    # Bob's and Rachel's rebuttals leave every question absent (no usable position), so both count as not answered.
    box = Box(fids=["r0-1", "r0-2"])
    favs = {"r0-1": "fix", "r0-2": "fix"}
    own_only = position(BOB, "r0-2", "fix")
    own_only["criticisms"] = [{"option": "fix", "problem": "AGAINST-OWN"}]
    unknown_option = dict(position(BOB, "r0-1", "fix"), favours="zzz")
    run(box, [stance(BOB, favs), stance(RACHEL, favs), stance(CARL, {"r0-1": "leave", "r0-2": "leave"}),
              rebut(BOB, unknown_option, own_only), rebut(RACHEL, position(RACHEL, "r0-99", "fix")),
              rebut(CARL, withdraw(CARL, "r0-1", why="   "), position(CARL, "r0-2", "leave"))])
    line = next((ln for ln in journal(box).splitlines() if ln.startswith("Review rebuttal round 0:")), "")
    h.test_result("T23: the summary counts the two seats with no usable answer as not answered",
                  "2 split, 0 unanimous; 3 call(s) made, 2 not answered" in line, line)


def t24_missing_option() -> None:
    options = [{"id": "fix", "label": "Fix", "consequence": "x"}, {"id": "leave", "label": "Leave", "consequence": "y"}]
    stance_pass = [{"expert": "A", "favours": "leave", "why": "SA", "origin": "stance"},
                   {"expert": "B", "favours": "fix", "why": "SB", "origin": "stance"}]
    supplied = [{"expert": "A", "favours": "zzz", "why": "GONE", "stance": "hold",
                 "criticisms": [{"option": "fix", "problem": "P1"}]},
                {"expert": "B", "favours": "fix", "why": "KEEP", "stance": "hold",
                 "criticisms": [{"option": "fix", "problem": "P2"}, {"option": "leave", "problem": "P3"},
                                {"option": "zzz", "problem": "P4"}]}]
    card = {"id": "q", "options": options, "panel": True, "expert_views": supplied}
    dropped: List[str] = []
    a, b = questions.reattach_stance_views(card, stance_pass, dropped)["expert_views"]
    h.test_result("T24: a rebuttal view whose option is gone is replaced by an absent no-positions view",
                  a.get("stance") == "absent" and a.get("absent_reason") == "no-positions" and "GONE" not in str(a),
                  repr(a))
    h.test_result("T24: the dropped position is recorded",
                  len(dropped) == 1 and "A's position" in dropped[0] and "zzz" in dropped[0], repr(dropped))
    h.test_result("T24: a kept rebuttal view keeps only criticisms of options the card has, not the favoured one",
                  b.get("why") == "KEEP" and [c.get("option") for c in b.get("criticisms") or []] == ["leave"]
                  and b.get("stance") == "hold", repr(b))


def t6_render() -> None:
    box = Box()
    run(box, split_stances() + holds()[:2] + [failed("review_rebuttal", CARL)])
    md = render(cards(box)["r0-1"])
    h.test_result("T6 (render): the failed seat's card line says it did not answer and its earlier view stands",
                  "Did not answer the rebuttal round" in md and "the earlier view and its criticisms stand." in md, md)
    h.test_result("T6 (render): the stances line counts the absent seat as answered and the summary names it",
                  "**Stances:** 3 of 3 experts answered." in md and "%s did not answer the round" % CARL in md, md)


def t8_render() -> None:
    # Carl withdraws and his stance carried a request for a human decision: the withdrawn line shows it.
    box = Box()
    carl_human = {"role": "review_stances", "label": "stances:" + CARL, "output": {"stances": [
        {"question_id": "r0-1", "favours": "leave", "why": "SWHY-CARL-r0-1",
         "criticisms": [{"option": "fix", "problem": "SCRIT-CARL-r0-1"}],
         "needs_human": {"reason": "HUMAN-MARK"}}]}}
    run(box, [stance(BOB, {"r0-1": "fix"}), stance(RACHEL, {"r0-1": "fix"}), carl_human] + WITHDRAW_CALLS)
    md = render(cards(box)["r0-1"])
    lines = md.splitlines()
    i = next((k for k, ln in enumerate(lines) if ln.startswith("- %s withdrew" % CARL)), -1)
    h.test_result("T8 (render): the stances line says how many withdrew",
                  "**Stances:** 3 of 3 experts answered, 1 withdrew." in md, md)
    h.test_result("T8 (render): a withdrawn seat's human request is shown under its withdrawn line",
                  i >= 0 and i + 1 < len(lines) and lines[i + 1] == "  - Asks for a human decision: HUMAN-MARK", md)


def t4_directions() -> None:
    box = Box(fids=["r0-1", "r0-2"])
    box.flow.set("directions", [{"text": "DIRECTION-MARK-X"}])
    both = [stance(BOB, {"r0-1": "fix", "r0-2": "fix"}), stance(RACHEL, {"r0-1": "fix", "r0-2": "fix"}),
            stance(CARL, {"r0-1": "leave", "r0-2": "fix"})]
    run(box, both + holds())
    calls = calls_of("review_rebuttal")
    prompts = [c["prompt"] for c in calls]
    h.test_result("T4 (directions): every rebuttal prompt carries the human's directions",
                  len(prompts) == 3 and all("DIRECTION-MARK-X" in p for p in prompts), repr(len(prompts)))
    bob_entry = next(e for e in common.reviewers("review") if e.get("name") == BOB)
    bob_prompt = next((c["prompt"] for c in calls if c["label"] == "rebuttal:" + BOB), "")
    h.test_result("T4 (persona): Uncle Bob's rebuttal prompt carries his persona file",
                  bool(bob_prompt) and common.persona_text(bob_entry) in bob_prompt, bob_prompt[:400])


def failed_seat_card(card: Doc, code: str, label: str) -> None:
    carl = views(card).get(CARL) or {}
    h.test_result("%s: the seat is absent with %s and its earlier view stands" % (label, code),
                  carl.get("stance") == "absent" and carl.get("absent_reason") == code
                  and carl.get("favours") == "leave" and carl.get("why") == "SWHY-CARL-r0-1", repr(carl))


def summary_line(box: Box) -> str:
    # The per-seat failure lines share the summary's prefix and come first, so match on the summary's own counts.
    return next((ln for ln in journal(box).splitlines()
                 if ln.startswith("Review rebuttal round 0:") and "call(s) made" in ln), "")


def t25_prompt() -> None:
    # Carl's request cannot be built: a skip with code `prompt`, no call for him.
    box = Box()
    real = review._rebuttal_prompt

    def broken(ctx: Any, entry: Any, name: str, *a: Any, **kw: Any) -> str:
        if name == CARL:
            raise RuntimeError("PROMPT-MARK")
        return real(ctx, entry, name, *a, **kw)

    review._rebuttal_prompt = broken  # type: ignore[assignment]
    try:
        run(box, split_stances() + holds()[:2])
    finally:
        review._rebuttal_prompt = real  # type: ignore[assignment]
    failed_seat_card(cards(box)["r0-1"], "prompt", "T25 prompt")
    line = summary_line(box)
    h.test_result("T25 prompt: the failure is journaled and counted as a skip, not as not answered",
                  "%s's request could not be prepared" % CARL in journal(box)
                  and "2 call(s) made, 0 not answered, 1 skipped" in line
                  and len(calls_of("review_rebuttal")) == 2, line)


def t26_no_output() -> None:
    # Carl's reply comes back not ok: no usable output, counted as not answered (not a skip).
    box = Box()
    real = heal.call

    def bad_reply(ctx: Any, spec: Any, *a: Any, **kw: Any) -> Any:
        res = real(ctx, spec, *a, **kw)
        if spec.role == "review_rebuttal" and spec.label == "rebuttal:" + CARL:
            return dataclasses.replace(res, ok=False, output=None)
        return res

    heal.call = bad_reply  # type: ignore[assignment]
    try:
        run(box, split_stances() + holds())
    finally:
        heal.call = real  # type: ignore[assignment]
    failed_seat_card(cards(box)["r0-1"], "no-output", "T26 no-output")
    h.test_result("T26 no-output: the reply is counted as a call made and not answered, with no skip",
                  "3 call(s) made, 1 not answered, 0 skipped" in summary_line(box), summary_line(box))


def t27_raise() -> None:
    # Carl's call raises something other than a FlowStop: code `call`, journaled as raised.
    box = Box()
    real = heal.call

    def raising(ctx: Any, spec: Any, *a: Any, **kw: Any) -> Any:
        if spec.role == "review_rebuttal" and spec.label == "rebuttal:" + CARL:
            raise RuntimeError("RAISE-MARK")
        return real(ctx, spec, *a, **kw)

    heal.call = raising  # type: ignore[assignment]
    try:
        run(box, split_stances() + holds())
    finally:
        heal.call = real  # type: ignore[assignment]
    failed_seat_card(cards(box)["r0-1"], "call", "T27 raise")
    jr = journal(box)
    h.test_result("T27 raise: the exception is journaled against Carl and counted as not answered",
                  "%s's call raised" % CARL in jr and "RAISE-MARK" in jr
                  and "3 call(s) made, 1 not answered, 0 skipped" in summary_line(box), summary_line(box))


def t28_roster() -> None:
    # Carl is removed from the reviewers after the stance pass: no call, code `roster`, a skip.
    box = Box()
    real_stances = review._stance_questions
    real_reviewers = common.reviewers
    drop = [False]

    def arm(*a: Any, **kw: Any) -> Any:
        drop[0] = True  # the rebuttal round reads the roster right after this, the stance pass has already run
        return real_stances(*a, **kw)

    def roster(context: str) -> List[Doc]:
        found = real_reviewers(context)
        return [e for e in found if not (drop[0] and e.get("name") == CARL)]

    review._stance_questions = arm  # type: ignore[assignment]
    common.reviewers = roster  # type: ignore[assignment]
    try:
        run(box, split_stances() + holds()[:2])
    finally:
        review._stance_questions = real_stances  # type: ignore[assignment]
        common.reviewers = real_reviewers  # type: ignore[assignment]
    failed_seat_card(cards(box)["r0-1"], "roster", "T28 roster")
    h.test_result("T28 roster: no call is made for the seat, and it is counted as a skip",
                  not any(c["label"] == "rebuttal:" + CARL for c in calls_of("review_rebuttal"))
                  and "2 call(s) made, 0 not answered, 1 skipped" in summary_line(box), summary_line(box))


for _name, _fn in (("T1", t1), ("T2", t2), ("T3", t3), ("T4", t4), ("T5/T12", t5_t12), ("T6", t6), ("T7", t7),
                   ("T8", t8), ("T8 repair", t8_repair), ("T9", t9), ("T10", t10), ("T10 attempts", t10_attempts),
                   ("T11/T17", t11_t17), ("T13", t13), ("T14", t14), ("T15", t15), ("T16", t16), ("T18", t18),
                   ("T19", t19), ("T20", t20), ("T21", t21),
                   ("T22 all move", t22_all_move), ("T22 backer failed", t22_backer_failed),
                   ("T22 no-stance and withdrawn", t22_no_stance_and_withdrawn), ("T22 no view", t22_no_view),
                   ("T23", t23_summary_counts), ("T24", t24_missing_option), ("T6 render", t6_render),
                   ("T8 render", t8_render), ("T4 directions", t4_directions)):
    section(_name, _fn)

for _name, _fn in (("T25 prompt", t25_prompt), ("T26 no-output", t26_no_output), ("T27 raise", t27_raise),
                   ("T28 roster", t28_roster)):
    section(_name, _fn)

h.summarize_and_exit()
