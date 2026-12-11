#!/usr/bin/env python3
"""Tests for approving the panel's agreed cards as one group (`approve-panel`). No real model is called."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-group-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from scripts.flow3 import consensus, context, epic_rulings, panel_decided, principles, questions, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

GROUP_HEADING = "## The panel agreed on these"
NOTHING_PLACED = {"answers": [], "directions": [], "unplaced": []}
_COUNTER = [0]


def sh(args, cwd):
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def make_ctx():
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    (clone / ".claude" / "flow.yaml").write_text(
        "provider: local\ncheck: {full: 'true'}\n"
        "questions: {trust: normal, panel_stances: true, consensus: show}\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Group approval\n\nThe body.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Group approval", clone)
    return context.build(flow)


def script(default_output=None):
    """Reset the fake model. With no output every call fails, so an unexpected call is loud."""
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    default = {"mode": "api_error", "status": 404} if default_output is None else {"output": default_output}
    SCRIPT.write_text(json.dumps({"calls": [], "default": default}))


def voice_calls():
    if not LOG.exists():
        return []
    return [r for r in (json.loads(x) for x in LOG.read_text().splitlines() if x.strip()) if r["role"] == "voice"]


def question(qid, picks=None):
    doc = {"id": qid, "question": "Question %s?" % qid, "context": "While editing src/mod.py the step hit %s." % qid,
           "options": [{"id": "a", "label": "Option A", "consequence": "A changes the module"},
                       {"id": "b", "label": "Option B", "consequence": "B adds a file"}],
           "recommended": "a", "kind": "architecture", "reversible": True, "themes": ["reuse"]}
    if picks:
        doc["expert_views"] = [{"expert": n, "favours": f, "why": "because", "criticisms": [], "origin": "stance"}
                               for n, f in zip(("Alice", "Contrarian Carl", "Bob"), picks)]
    return doc


def agreed(qid):
    return question(qid, ("a", "a", "a"))


def make_batch(qs, held=(), stage="plan", overruled=()):
    """A real open batch from `resolve`; the ids in `held` are held out, all others are not. The ids in
    `overruled` were overruled by the human in this flow before the batch is resolved."""
    ctx = make_ctx()
    for qid in overruled:
        principles.mark_overruled(ctx.repo, ctx.flow.name, qid, "b", "I want B")
    script()
    real = consensus.held_out
    consensus.held_out = lambda flow_name, qid: qid in held
    try:
        questions.resolve(ctx, stage, qs)
    finally:
        consensus.held_out = real
    return ctx


def batch_of(ctx):
    return questions.open_batch(ctx.flow)


def cards_of(ctx):
    return {c["id"]: c for c in batch_of(ctx)["cards"]}


def edit_card(ctx, cid, change):
    batch = batch_of(ctx)
    change(next(c for c in batch["cards"] if c["id"] == cid))
    questions._save_batch(ctx.flow, batch)


def rows_of(ctx):
    return principles.read_decisions(ctx.repo)


def row_ids(ctx):
    return sorted(r["id"] for r in rows_of(ctx))


def open_ids(ctx):
    return [c["id"] for c in batch_of(ctx)["cards"] if c["status"] == "open"]


def three_and_plain():
    return make_batch([agreed("Q1"), agreed("Q2"), agreed("Q3"), question("P1")])


def section(md, heading):
    """The text from `heading` up to the next `## ` heading."""
    start = md.index(heading)
    end = md.find("\n## ", start + len(heading))
    return md[start:end if end >= 0 else len(md)].rstrip()


def test_t1_approve_panel_answers_each_grouped_card_with_its_pick():
    ctx = three_and_plain()
    saved = cards_of(ctx)
    assert questions.GROUP_TOKEN == "approve-panel"
    assert questions.panel_group(batch_of(ctx)["cards"]) == ["Q1", "Q2", "Q3"]

    res = questions.apply_reply(ctx, "approve-panel")

    assert sorted(res["answered"]) == ["Q1", "Q2", "Q3"]
    assert res["still_open"] == ["P1"] and open_ids(ctx) == ["P1"]
    assert row_ids(ctx) == ["Q1", "Q2", "Q3"]
    for row in rows_of(ctx):
        ev = saved[row["id"]]["consensus_eval"]
        assert row["answer"] == ev["pick"] == "a"
        assert row["source"] == "human"
        assert row["reason"] == "approved with the panel group"
        assert row["consensus_pick"] == ev["pick"]
        assert row["consensus_shown"] is True
        assert row["consensus_voters"] == ev["voters"]
        assert row["answered_in_group"] is True
        assert row["consensus_split"] is None


def test_t2_grouped_row_matches_individual_row():
    ctx = make_batch([agreed("Q1"), agreed("Q2")])
    path = ctx.flow.path / "questions.json"
    before = path.read_text()
    questions.apply_reply(ctx, "approve-panel")
    grouped = next(r for r in rows_of(ctx) if r["id"] == "Q1")
    path.write_text(before)  # the same card, open again
    seen = len(rows_of(ctx))
    questions.apply_reply(ctx, "Q1: a")
    single = next(r for r in rows_of(ctx)[seen:] if r["id"] == "Q1")

    assert grouped["answered_in_group"] is True
    assert single["answered_in_group"] is False
    skip = {"ts", "verbatim", "reason", "answered_in_group"}
    assert {k: v for k, v in grouped.items() if k not in skip} == {k: v for k, v in single.items() if k not in skip}


def test_t3_non_agreements_are_never_grouped():
    ctx = make_batch([agreed("HELD"), agreed("OVER"), question("SPLIT", ("a", "b", "a")),
                      question("DIFF", ("b", "b", "b")), agreed("MERGED")], held=("HELD",))
    edit_card(ctx, "OVER", lambda c: c["consensus_eval"].update(overruled=True))
    edit_card(ctx, "MERGED", lambda c: c.update(covers=[
        {"finding_id": "f1", "lens": "security", "title": "One"},
        {"finding_id": "f2", "lens": "tests", "title": "Two"}]))
    cards = cards_of(ctx)
    assert cards["HELD"]["consensus_eval"]["shown"] is False
    assert cards["SPLIT"]["consensus_eval"]["pick"] is None
    assert cards["DIFF"]["consensus_eval"]["pick"] == "b" and "consensus" not in cards["DIFF"]

    assert questions.panel_group(batch_of(ctx)["cards"]) == []
    res = questions.apply_reply(ctx, "approve-panel")

    assert res["answered"] == []
    assert open_ids(ctx) == ["HELD", "OVER", "SPLIT", "DIFF", "MERGED"]
    assert rows_of(ctx) == []


def test_t4_an_explicit_line_beats_the_group():
    ctx = three_and_plain()
    script()

    questions.apply_reply(ctx, "approve-panel\nQ2: b")

    rows = {r["id"]: r for r in rows_of(ctx)}
    assert sorted(rows) == ["Q1", "Q2", "Q3"]
    assert rows["Q2"]["answer"] == "b" and rows["Q2"]["answered_in_group"] is False
    for cid in ("Q1", "Q3"):
        assert rows[cid]["answer"] == "a" and rows[cid]["answered_in_group"] is True
    assert voice_calls() == []


def test_t5_except_leaves_the_named_card_open_in_any_case():
    for reply in ("approve-panel except Q2", "approve-panel except q2"):
        ctx = three_and_plain()
        script(NOTHING_PLACED)

        questions.apply_reply(ctx, reply)

        assert row_ids(ctx) == ["Q1", "Q3"], reply
        assert open_ids(ctx) == ["Q2", "P1"], reply


def test_t6_unknown_except_id_approves_nothing_through_the_group():
    ctx = three_and_plain()
    script(NOTHING_PLACED)

    res = questions.apply_reply(ctx, "approve-panel except Q9\nQ1: b")

    rows = rows_of(ctx)
    assert [(r["id"], r["answer"], r["answered_in_group"]) for r in rows] == [("Q1", "b", False)]
    assert open_ids(ctx) == ["Q2", "Q3", "P1"]
    assert "Q9" in res["summary"] and "not an open question" in res["summary"]


def test_t7_free_text_beside_the_token_blocks_the_group():
    ctx = three_and_plain()
    script(NOTHING_PLACED)

    res = questions.apply_reply(ctx, "approve-panel\nbut I am not sure about the naming")

    assert res["answered"] == [] and rows_of(ctx) == []
    assert open_ids(ctx) == ["Q1", "Q2", "Q3", "P1"]
    assert "approve-panel" in res["summary"] and "not applied" in res["summary"]


def test_t8_nothing_to_approve():
    ctx = make_batch([question("P1")])
    script(NOTHING_PLACED)

    res = questions.apply_reply(ctx, "approve-panel")

    assert res["answered"] == [] and rows_of(ctx) == []
    assert open_ids(ctx) == ["P1"]
    summary = res["summary"].lower()
    assert "nothing" in summary and "approved" in summary


def test_t8_approving_twice_writes_each_row_once():
    ctx = three_and_plain()
    script(NOTHING_PLACED)

    questions.apply_reply(ctx, "approve-panel")
    again = questions.apply_reply(ctx, "approve-panel")

    assert again["answered"] == []
    assert row_ids(ctx) == ["Q1", "Q2", "Q3"]


def test_t9_render_shows_count_and_group_section():
    ctx = make_batch([question("P1"), agreed("Q1"), agreed("HELD"), agreed("Q2")], held=("HELD",))
    batch = batch_of(ctx)

    md = questions.render_md(batch)

    assert "2 the panel agreed on, 2 need you." in md.splitlines()
    group = section(md, GROUP_HEADING)
    assert "Q1" in group and "Q2" in group and "approve-panel" in group
    assert "HELD" not in group and "P1" not in group
    places = [md.index("## [%s]" % cid) for cid in ("P1", "Q1", "HELD", "Q2")]
    assert places == sorted(places)
    assert md.index(GROUP_HEADING) < places[0]
    ungrouped = dict(batch, cards=[c for c in batch["cards"] if c["id"] in ("P1", "HELD")])
    assert section(md, "## [HELD]") == section(questions.render_md(ungrouped), "## [HELD]")


def test_t10_one_grouped_card_has_a_count_but_no_section():
    ctx = make_batch([agreed("Q1"), question("P1"), question("P2")])

    md = questions.render_md(batch_of(ctx))

    assert "1 the panel agreed on, 2 need you." in md.splitlines()
    assert GROUP_HEADING not in md


def test_t10_no_grouped_card_changes_nothing():
    ctx = make_batch([question("P1"), agreed("HELD")], held=("HELD",))

    md = questions.render_md(batch_of(ctx))

    assert "the panel agreed on" not in md
    assert GROUP_HEADING not in md
    assert "approve-panel" not in md


def test_t11_grouped_approvals_are_the_humans_rulings():
    ctx = three_and_plain()
    noted = []

    class NotingEpic:
        @staticmethod
        def note_answer(ctx, card, answer, batch_id):
            noted.append((card["id"], answer.source, answer.in_group))

    real = questions._epic
    questions._epic = lambda: NotingEpic
    try:
        res = questions.apply_reply(ctx, "approve-panel")
    finally:
        questions._epic = real

    assert sorted(noted) == [(cid, "human", True) for cid in ("Q1", "Q2", "Q3")]
    journal = (ctx.flow.path / "journal.md").read_text()
    for cid in ("Q1", "Q2", "Q3"):
        assert "Recorded %s: Option A (you approved the panel's pick)" % cid in res["summary"].splitlines()
        assert "Question %s answered by you" % cid in journal


def test_t12_a_pick_that_is_not_an_option_is_not_grouped():
    ctx = three_and_plain()

    def stale(card):
        card["consensus_eval"]["pick"] = "zz"
        card["consensus"]["option"] = "zz"

    edit_card(ctx, "Q2", stale)
    assert questions.panel_group(batch_of(ctx)["cards"]) == ["Q1", "Q3"]

    questions.apply_reply(ctx, "approve-panel")

    assert row_ids(ctx) == ["Q1", "Q3"]
    assert open_ids(ctx) == ["Q2", "P1"]


def test_t13_unreadable_overrules_block_the_group():
    real = panel_decided.overruled_ids
    panel_decided.overruled_ids = lambda repo, flow_name: (set(), "the decision log could not be read")
    try:
        ctx = make_batch([agreed("Q1"), agreed("Q2")])
    finally:
        panel_decided.overruled_ids = real
    card = cards_of(ctx)["Q1"]
    assert card["consensus_eval"]["overrule_unknown"] is True
    assert card["consensus_eval"]["shown"] is True
    assert questions.panel_group(batch_of(ctx)["cards"]) == []

    res = questions.apply_reply(ctx, "approve-panel")

    assert res["answered"] == [] and rows_of(ctx) == []
    assert open_ids(ctx) == ["Q1", "Q2"]
    assert "approve-panel: your earlier overrules could not be read" in res["summary"]
    assert "answer these cards one by one: Q1: a, Q2: a" in res["summary"]


def test_t14_except_with_no_id_approves_nothing():
    ctx = three_and_plain()
    script(NOTHING_PLACED)

    res = questions.apply_reply(ctx, "approve-panel except")

    assert res["answered"] == [] and rows_of(ctx) == []
    assert open_ids(ctx) == ["Q1", "Q2", "Q3", "P1"]
    assert "needs at least one card id" in res["summary"]


def test_t15_near_misses_of_the_token_are_withheld_and_not_applied():
    for reply in ("approve panel", "Approve-Panel!", "- approve-panel"):
        ctx = three_and_plain()
        script(NOTHING_PLACED)

        res = questions.apply_reply(ctx, reply)

        assert res["answered"] == [] and rows_of(ctx) == [], reply
        assert open_ids(ctx) == ["Q1", "Q2", "Q3", "P1"], reply
        assert "approve-panel was not applied" in res["summary"], reply
        assert "you wrote" in res["summary"], reply


def test_t16_group_lines_are_kept_from_the_interpreter():
    ctx = three_and_plain()
    script(NOTHING_PLACED)

    res = questions.apply_reply(ctx, "approve-panel except Q2\nQ1: b\nwording XYZZY")

    assert rows_of(ctx) == []
    assert open_ids(ctx) == ["Q1", "Q2", "Q3", "P1"]
    prompts = [r["prompt"] for r in voice_calls()]
    assert prompts and any("XYZZY" in p for p in prompts)
    assert all("except Q2" not in p for p in prompts)
    assert "approve-panel was not applied" in res["summary"]


def test_t17_the_token_inside_free_text_is_kept_and_cannot_approve():
    ctx = three_and_plain()
    script(model_says([("Q1", "b"), ("Q2", "a"), ("Q3", "a")]))

    res = questions.apply_reply(ctx, "Q1: b\nthe approve-panel idea XYZZY")

    prompts = [r["prompt"] for r in voice_calls()]
    assert any("idea XYZZY" in p for p in prompts)
    assert any("the approve-panel idea XYZZY" in p for p in prompts)
    assert res["answered"] == ["Q1"] and open_ids(ctx) == ["Q2", "Q3", "P1"]
    assert "approve-panel was not applied" in res["summary"]


def test_t18_rejected_group_lines_say_why():
    ctx = three_and_plain()
    script(NOTHING_PLACED)

    res = questions.apply_reply(ctx, "approve-panel\nq1: a")
    assert "unknown card id q1 (write it as Q1)" in res["summary"]

    script(NOTHING_PLACED)
    res = questions.apply_reply(ctx, "approve-panel\nQ2: z")
    assert "Q2 has no option z" in res["summary"]

    script(NOTHING_PLACED)
    res = questions.apply_reply(ctx, "approve-panel\nQ3: a\nQ3: b")
    assert "conflicting picks for Q3" in res["summary"]

    assert rows_of(ctx) == []
    assert open_ids(ctx) == ["Q1", "Q2", "Q3", "P1"]


def test_t19_a_grouped_answer_carries_no_reason_into_the_fleet_rulings():
    ctx = make_batch([agreed("Q1")])
    card = cards_of(ctx)["Q1"]
    captured: List[Dict[str, Any]] = []
    real = (epic_rulings.group_of, epic_rulings.read_rulings, epic_rulings.add_ruling)
    epic_rulings.group_of = lambda repo, issue: {"repo": "r", "id": "f1"}
    epic_rulings.read_rulings = lambda repo, fid: []
    epic_rulings.add_ruling = lambda repo, fid, row: captured.append(row) or "ruling-1"
    try:
        grouped = Answer("Q1", "a", "Option A", "human", reason=questions.GROUP_REASON, in_group=True)
        epic_rulings.note_answer(ctx, card, grouped, "b1")
        single = Answer("Q1", "a", "Option A", "human", reason="my own words", in_group=False)
        epic_rulings.note_answer(ctx, card, single, "b1")
    finally:
        epic_rulings.group_of, epic_rulings.read_rulings, epic_rulings.add_ruling = real

    assert len(captured) == 2
    assert captured[0]["reason"] == ""
    assert captured[1]["reason"] == "my own words"


def test_t20_an_overrule_of_a_grouped_row_is_not_grouped():
    ctx = three_and_plain()
    script(NOTHING_PLACED)
    questions.apply_reply(ctx, "approve-panel")
    first = [r for r in rows_of(ctx) if r["id"] == "Q1"][-1]
    assert first["answered_in_group"] is True

    principles.mark_overruled(ctx.repo, ctx.flow.name, "Q1", "b", "I want B")

    last = [r for r in rows_of(ctx) if r["id"] == "Q1"][-1]
    assert last.get("overruled") is True
    assert last.get("answered_in_group") is False


def test_t21_every_agreed_card_excluded_gets_its_own_summary():
    ctx = three_and_plain()
    script(NOTHING_PLACED)

    res = questions.apply_reply(ctx, "approve-panel except Q1 Q2 Q3")

    assert res["answered"] == [] and rows_of(ctx) == []
    assert "every card the panel agreed on was excluded or answered on its own line" in res["summary"]


def test_t22_an_overruled_pick_is_never_offered_by_the_group_at_review_or_plan():
    for stage in ("plan", "review"):
        ctx = make_batch([agreed("Q1"), agreed("Q2")], stage=stage, overruled=("Q1",))
        card = cards_of(ctx)["Q1"]
        assert card["consensus_eval"]["overruled"] is True, stage
        assert card["consensus_eval"]["shown"] is True, stage
        assert "overrule_unknown" not in card["consensus_eval"], stage
        assert cards_of(ctx)["Q2"]["consensus_eval"].get("overruled") is not True, stage
        assert questions.panel_group(batch_of(ctx)["cards"]) == ["Q2"], stage

        before = [r for r in rows_of(ctx) if r["id"] == "Q1"]
        assert len(before) == 1, stage  # the overrule row written by the setup

        script(NOTHING_PLACED)
        res = questions.apply_reply(ctx, "approve-panel")

        assert sorted(res["answered"]) == ["Q2"], stage
        assert row_ids(ctx) == ["Q1", "Q2"], stage
        assert [r for r in rows_of(ctx) if r["id"] == "Q1"] == before, stage
        assert open_ids(ctx) == ["Q1"], stage


def model_says(answers=(), directions=()):
    """A voice result: `answers` are (card id, option id) pairs, all confident."""
    return {"answers": [{"question_id": c, "option_id": o, "answer": o or "go with the panel", "reason_quote": "",
                         "confidence": "high"} for c, o in answers],
            "directions": [{"text": d, "quote": d} for d in directions], "unplaced": []}


def test_t23_an_exact_group_line_is_never_called_malformed():
    for reply in ("approve-panel\nuse postgres please", "approve-panel\nq1: a", "approve-panel\nQ2: z",
                  "approve-panel except Q2\nQ1: b\nsome words", "APPROVE-PANEL\nQ3: a\nQ3: b"):
        ctx = three_and_plain()
        script(NOTHING_PLACED)

        summary = questions.apply_reply(ctx, reply)["summary"]

        assert "approve-panel was not applied" in summary, reply
        for wrong in ("you wrote", "write the line as exactly", "were not read"):
            assert wrong not in summary, (reply, summary)


def test_t24_free_text_reaches_the_interpreter_unaltered_and_binds():
    for text in ("never approve-panel without asking me", "rename the approve-panel-button component",
                 "approve panel changes only behind a flag", "Approve panel layout as is",
                 "approve-panel except Q2 but keep snake_case", "approve panel.", "_approve-panel_"):
        ctx = three_and_plain()
        script(model_says(directions=[text]))

        res = questions.apply_reply(ctx, text)

        prompts = [r["prompt"] for r in voice_calls()]
        assert any(text in p for p in prompts), text
        assert res["directions"] == [text], (text, res)
        assert rows_of(ctx) == [], text


def test_t25_the_model_cannot_approve_the_group_from_a_mixed_or_malformed_reply():
    everything = [("Q1", "a"), ("Q2", "a"), ("Q3", ""), ("P1", "a")]
    for reply in ("approve-panel\nbut P1 take A", "approve panel, P1 a", "- approve-panel and P1 is A",
                  "_approve-panel_ plus P1 a", "please approve\u2013panel; P1 a",
                  "approve-panel except Q2 and Q3\nP1 gets A"):
        ctx = three_and_plain()
        script(model_says(everything))

        res = questions.apply_reply(ctx, reply)

        assert res["answered"] == ["P1"], (reply, res)
        assert open_ids(ctx) == ["Q1", "Q2", "Q3"], reply
        assert row_ids(ctx) == ["P1"], reply
        for cid in ("Q1", "Q2", "Q3"):
            assert "Could not place: %s:" % cid in res["summary"], (reply, res)


def test_t26_the_humans_own_pick_beside_the_token_still_counts():
    ctx = three_and_plain()
    script(model_says([("Q1", "a"), ("Q2", "b"), ("Q3", "a")]))

    res = questions.apply_reply(ctx, "approve-panel\nQ1: a\nfor Q2 I want B")

    assert res["answered"] == ["Q1", "Q2"], res
    assert [(r["id"], r["answer"], r["answered_in_group"]) for r in rows_of(ctx)] == [
        ("Q1", "a", False), ("Q2", "b", False)]


def test_t27_unreadable_overrules_do_not_list_cards_just_answered():
    real = panel_decided.overruled_ids
    panel_decided.overruled_ids = lambda repo, flow_name: (set(), "the decision log could not be read")
    try:
        ctx = make_batch([agreed("Q1"), agreed("Q2")])
    finally:
        panel_decided.overruled_ids = real

    summary = questions.apply_reply(ctx, "approve-panel\nQ1: a")["summary"]

    assert "answer these cards one by one: Q2: a" in summary.splitlines()[-2], summary
    assert "Q1: a, Q2: a" not in summary

    summary = questions.apply_reply(ctx, "approve-panel\nQ2: a")["summary"]
    assert "one by one" not in summary, summary


def test_t28_the_journal_says_applied_only_where_something_could_be():
    real = panel_decided.overruled_ids
    panel_decided.overruled_ids = lambda repo, flow_name: (set(), "the decision log could not be read")
    try:
        for stage in ("plan", "review"):  # consensus is `show`
            ctx = make_batch([agreed("Q1")], stage=stage)
            journal = (ctx.flow.path / "journal.md").read_text()
            assert "shown, not applied" not in journal, stage
            assert "earlier overrules could not be read (the decision log could not be read)" in journal, stage
            assert "approve-panel is unavailable" in journal, stage
    finally:
        panel_decided.overruled_ids = real


if __name__ == "__main__":
    failed = []
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS %s" % name)
            except Exception as exc:  # report every behaviour, not only the first that fails
                failed.append(name)
                print("FAIL %s: %r" % (name, exc))
    sys.exit(1 if failed else 0)
