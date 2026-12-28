#!/usr/bin/env python3
"""T26: splitting a parent with an open before-merge step asks which child gets it. The chosen child's body gains
the step under '## Human steps', and no child body holds a stored result. No real model is called: the fake claude
binary answers. The provider is the local one."""

import _test_harness  # noqa: F401  (isolates direct runs)

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flow3_implement_common import TMP, Box  # noqa: E402

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import context, plan_split, repoconfig  # noqa: E402
from scripts.flow3.steps import plan_split_step  # noqa: E402
from scripts.flow3.types import Answer, FlowStop  # noqa: E402

h = Harness("flow3 plan split step human steps")

RESULT = "proj-alpha-123456"
NOW = "2026-12-26T10:00:00+00:00"
DONE_STEP, OPEN_STEP = "Create the cloud project", "Turn on billing"
BODY = ("# Big ticket\n\n\nAdd many things.\n\n## Human steps\n- [ ] %s\n  Bring back: the project ID\n"
        "- [ ] %s (before merge)\n" % (DONE_STEP, OPEN_STEP))
TITLES = ["Split A", "Split B", "Split C"]
CHOSEN = 1  # not the first or the last, so a default placement cannot pass
UNITS = [["u1", "u2", "u3"], ["u4", "u5"], ["u6"]]
SPLIT = {"tickets": [{"title": t, "summary": "A part.", "units": u, "after": [i - 1] if i else [],
                      "tests": [] if i else ["t1"]} for i, (t, u) in enumerate(zip(TITLES, UNITS))],
         "why": "Each part ships alone."}
PLAN = {"goal": "Add many things", "non_goals": [], "acceptance_criteria": [{"id": "c1", "text": "It works"}],
        "units": [dict({"id": "u%d" % i, "title": "Part %d" % i, "files": ["src/m%d.py" % i], "steps": ["do it"],
                        "acceptance": ["c1"]}, **({"after": ["u%d" % (i - 1)]} if i > 1 else {}))
                  for i in range(1, 7)],
        "interfaces": [], "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_m1.py",
                                         "home": "tests/test_m1.py"}]}


def names_child(option, index):
    """True when the card option stands for that child, by its title or its ticket number."""
    text = "%s %s" % (option.get("label"), option.get("consequence"))
    label = str(option.get("label"))
    return TITLES[index] in label or bool(re.search(r"(?i)\bticket %d\b" % (index + 1), label)) or (
        not any(t in label for t in TITLES) and TITLES[index] in text)


class Settle:
    """Answers at once: split on the split card, and the chosen child on the card that names the open step."""

    def __init__(self):
        self.step_cards = []

    def __call__(self, ctx, d, qs, tag, source_role, session):
        answers = {}
        for q in qs:
            option = "split" if q["id"] == plan_split.SPLIT_ID else None
            if option is None and OPEN_STEP in "%s %s" % (q.get("question"), q.get("context")):
                self.step_cards.append(q)
                option = next((o["id"] for o in q["options"] if names_child(o, CHOSEN)), None)
            if option is None:
                return None
            answers[q["id"]] = Answer(question_id=q["id"], option_id=option, text=option, source="human", reason="")
        return answers


def run_split():
    box = Box("split-steps")
    external = repoconfig.external_config_file(box.clone)
    external.parent.mkdir(parents=True, exist_ok=True)
    external.write_text((box.clone / ".claude" / "flow.yaml").read_text())
    issues = TMP / "split-steps-origin.git" / "flow3" / "issues"
    issues.mkdir(parents=True, exist_ok=True)
    (issues / "1.md").write_text(BODY)
    box.script([{"role": "plan_split", "output": SPLIT}, {"role": "plan_split_ready", "output": {"gaps": []}}])
    ctx = context.build(box.flow)

    from scripts.flow3 import human_steps as hs  # imported here so a missing module is reported as a failure
    book = hs.sync(box.flow, ctx.provider.get_issue(1))
    hs.complete(box.flow, book.steps[0].id, RESULT, now=NOW)

    d = {"syn": {"status": "done", "plan": PLAN, "questions": []}, "session": "SYN-SESSION"}
    settle = Settle()
    stop = None
    try:
        plan_split_step.check(ctx, d, settle, lambda dd: box.flow.set_data("plan", dd))
    except FlowStop as exc:
        stop = exc
    filed = (d.get("split") or {}).get("filed") or []
    bodies = [ctx.provider.get_issue(r["number"]).body for r in filed if r.get("number")]
    return hs, settle, stop, bodies


try:
    hs, settle, stop, bodies = run_split()
    cards = settle.step_cards
    h.test_result("T26: one card asks which child gets the open before-merge step, offering each child",
                  len(cards) == 1 and all(any(names_child(o, i) for o in cards[0]["options"]) for i in range(3)),
                  repr(cards))
    h.test_result("T26: the split files all three children", stop is not None and stop.cls == "split"
                  and len(bodies) == 3, repr((stop, len(bodies))))
    placed = [[s.when for s in hs.parse(b)[0] if OPEN_STEP in s.text] for b in bodies]
    h.test_result("T26: only the chosen child has the step under '## Human steps', still before the merge",
                  placed == [[], ["before_merge"], []]
                  and OPEN_STEP in hs.split_body(bodies[CHOSEN])[1], repr(placed))
    h.test_result("T26: no child body contains a stored result",
                  len(bodies) == 3 and not any(RESULT in b for b in bodies), repr(bodies))
except Exception as exc:
    h.test_result("T26 raised", False, repr(exc))


# ---- review fixes: F39 (cut keeps whole step lines), F1 (the chosen child must still match), F54 (results folder),
# ---- F67/F68 (a corrupt record is a stop, not a crash) ----
import os  # noqa: E402
import stat  # noqa: E402

from scripts.flow3 import context as _context, human_steps as _hs  # noqa: E402


def f39_cut_keeps_whole_step_lines():
    steps = "".join("- [ ] Step number %04d with some words in it\n" % i for i in range(3000))
    big = "# T\n\n" + "x" * 70000 + "\n\n## Human steps\n" + steps
    out = plan_split_step._cut(big)
    section = _hs.split_body(out)[1]
    lines = [ln for ln in section.split("\n") if ln.strip()]
    h.test_result("F39: a body over the limit is cut to fit", len(out) <= plan_split.MAX_BODY, len(out))
    h.test_result("F39: the steps section survives, from the first step, whole lines only",
                  lines[0].startswith("- [ ] Step number 0000") and all(
                      ln.startswith("- [ ] Step number ") and ln.endswith("in it") for ln in lines[:-1]), lines[:2])
    h.test_result("F39: a cut section says that steps were left out", "more steps were left out" in lines[-1], lines[-1])
    small = "# T\n\n## Human steps\n- [ ] One\n"
    h.test_result("F39: a body within the limit is untouched", plan_split_step._cut(small) == small)


def fixture_ctx(name):
    box = Box(name)
    external = repoconfig.external_config_file(box.clone)
    external.parent.mkdir(parents=True, exist_ok=True)
    external.write_text((box.clone / ".claude" / "flow.yaml").read_text())
    issues = TMP / (name + "-origin.git") / "flow3" / "issues"
    issues.mkdir(parents=True, exist_ok=True)
    (issues / "1.md").write_text(BODY)
    return box, _context.build(box.flow)


def f1_chosen_child_must_still_match():
    box, ctx = fixture_ctx("split-child")
    saved = []
    d = {"syn": {"status": "done", "plan": PLAN, "questions": []}}
    st = plan_split_step._state(d)
    st["proposal"] = {"tickets": [{"title": t} for t in TITLES]}
    answers = {plan_split_step.HUMAN_CARD: Answer(question_id=plan_split_step.HUMAN_CARD, option_id="child-1",
                                                  text="", source="human", reason="")}
    plan_split_step.take_child_answer(ctx, d, answers, lambda dd: saved.append(1))
    h.test_result("F1: the choice is kept with the ticket's title", st.get("human_child") == 1
                  and st.get("human_child_title") == TITLES[1], repr(st))
    for bad in ("child-9", "child--1", "child-x"):
        d2 = {}
        plan_split_step._state(d2)["proposal"] = {"tickets": [{"title": t} for t in TITLES]}
        plan_split_step.take_child_answer(ctx, d2, {plan_split_step.HUMAN_CARD: Answer(
            question_id=plan_split_step.HUMAN_CARD, option_id=bad, text="", source="human", reason="")}, lambda dd: None)
        h.test_result("F1: an out-of-range or malformed choice %r is ignored" % bad,
                      plan_split_step._state(d2).get("human_child") is None)
    tickets = st["proposal"]["tickets"]
    h.test_result("F1: a choice that still matches its ticket is used", plan_split_step._chosen_child(d, tickets) == 1)
    st["proposal"]["tickets"] = [{"title": "Other"}, {"title": "Renamed"}, {"title": "Third"}]
    try:
        plan_split_step._chosen_child(d, st["proposal"]["tickets"])
        refused = None
    except FlowStop as exc:
        refused = exc
    h.test_result("F1: a choice whose ticket changed is refused, resumable", refused is not None and refused.resumable
                  and refused.cls == "human", repr(refused))
    plan_split_step._check_child(ctx, d, lambda dd: saved.append(2))
    h.test_result("F1: _check_child forgets the choice so the card is asked again",
                  st.get("human_child") is None and st.get("human_child_title") is None and 2 in saved, repr(st))
    journal = (box.flow.path / "journal.md")
    h.test_result("F1: and the journal says so", journal.is_file() and "no longer matches the split" in journal.read_text())


def f54_results_folder_is_private_and_purged():
    box, ctx = fixture_ctx("split-results")
    plan_split_step._write_results(ctx, 7, [{"step": "s", "text": "t", "result": RESULT}])
    folder = plan_split_step._results_dir(ctx.repo)
    file = folder / "7.json"
    h.test_result("F54: the results folder and the folder above it are 0700, the file 0600",
                  stat.S_IMODE(folder.stat().st_mode) == 0o700 and stat.S_IMODE(folder.parent.stat().st_mode) == 0o700
                  and stat.S_IMODE(file.stat().st_mode) == 0o600)
    os.chmod(folder, 0o755)
    plan_split_step._results_dir(ctx.repo)
    h.test_result("F54: a folder made earlier with a wider mode is tightened", stat.S_IMODE(folder.stat().st_mode) == 0o700)
    h.test_result("F54: purge_results removes the child's file", plan_split_step.purge_results(ctx.repo, 7)
                  and not file.exists())
    h.test_result("F54: purging again, or a name that is not there, is a quiet False",
                  plan_split_step.purge_results(ctx.repo, 7) is False and plan_split_step.purge_results("", 7) is False)
    plan_split_step._write_results(ctx, 8, [{"step": "s", "text": "t", "result": RESULT}])
    plan_split_step.purge_results(ctx.repo, 7)
    h.test_result("F54: another child's file is left alone", (folder / "8.json").is_file())


def f67_corrupt_record_is_an_environment_stop():
    box, ctx = fixture_ctx("split-corrupt")
    _hs.sync(box.flow, ctx.provider.get_issue(1))

    def corrupt(doc):
        doc["data"][_hs.KEY]["steps"] = "garbage"

    box.flow.update(corrupt)
    for label, call in (("_open_before_merge", lambda: plan_split_step._open_before_merge(ctx)),
                        ("_parent_results", lambda: plan_split_step._parent_results(ctx)),
                        ("_without_results", lambda: plan_split_step._without_results(ctx, "text"))):
        try:
            call()
            stop = None
        except FlowStop as exc:
            stop = exc
        except Exception as exc:  # a raw StepError would be a crash
            stop = exc
        h.test_result("F67/F68: %s on a corrupt record is an environment stop, not resumable" % label,
                      isinstance(stop, FlowStop) and stop.cls == "environment" and not stop.resumable, repr(stop))


for scenario in (f39_cut_keeps_whole_step_lines, f1_chosen_child_must_still_match,
                 f54_results_folder_is_private_and_purged, f67_corrupt_record_is_an_environment_stop):
    try:
        scenario()
    except Exception as exc:
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
