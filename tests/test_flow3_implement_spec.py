#!/usr/bin/env python3
"""Spec tests for typed answers in the implement stage (#1232). The agents, the voice split included, are the
fake claude binary; the free-text reader is stubbed in process."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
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

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import implement, work  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 typed answers in the implement stage")
FILES = {"tests/test_a.py": "def test_one():\n    assert True\n",
         "tests/test_old.py": "def test_old():\n    assert 1 == 1\n    assert 2 == 2\n"}
DONE = {"status": "done", "summary": "did it"}


def box(issue, calls, fast="true", tests="true", edits=()):
    """A sandbox with a one-unit plan and the fake claude scripted by `calls`."""
    origin, clone = TMP / ("o%d.git" % issue), TMP / ("c%d" % issue)
    yml = "provider: local\ncheck: {fast: '%s', full: '%s', tests: '%s {files}'}\n" % (fast, fast, tests)
    seeded_repo(TMP, origin, clone, dict(FILES, **{".claude/flow.yaml": yml}), set_head=True)
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "T%d" % issue, clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    flow.set("protected", ["tests/test_a.py"])
    flow.set_data("worktree", {"base_sha": gitops.head_sha(clone)})
    flow.set_data("spec_tests", {"files": ["tests/test_a.py"], "commit": None, "skipped": ""})
    flow.set_data("plan", {"phase": "done", "plan": {
        "goal": "g", "non_goals": [], "acceptance_criteria": [{"id": "ac1", "text": "it works"}],
        "units": [{"id": "u1", "title": "first", "files": ["src/a.py"], "steps": ["write a"], "acceptance": ["ac1"]}],
        "interfaces": [], "untestable_reason": "", "existing_test_edits": list(edits),
        "test_spec": [{"id": "t1", "behaviour": "f works", "test_file": "tests/test_a.py"}]}})
    script = TMP / ("script%d.json" % issue)
    script.write_text(json.dumps({"calls": calls, "default": {"output": DONE}}))
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
    os.environ["FLOW3_FAKE_LOG"] = str(TMP / ("log%d.jsonl" % issue))
    return context.build(flow), clone


def call(role, label, output=DONE, **write):
    return {"role": role, "label": label, "output": output,
            "write_files": {"src/a.py" if k == "src" else "tests/test_old.py": v for k, v in write.items()}}


def reader(option_id):
    """A stand-in for read_free_text: every card reads clearly as `option_id` (none when empty)."""
    def read(ctx, stage, card, answer):
        return questions.FreeTextReading(option_id=option_id, instruction=answer.text, clear=True, heard=answer.text,
                                         plan_instead=False, pivot=False, directions=[])
    questions.read_free_text = read


def open_cards(ctx):
    return [c for c in (questions.open_batch(ctx.flow) or {}).get("cards", []) if c["status"] == "open"]


def run_stage(ctx):
    """(result kind, error). A stop or a crash is reported by the assertions."""
    try:
        return implement.run(ctx).kind, ""
    except (FlowStop, RuntimeError) as exc:
        return "", repr(exc)


def reply(ctx, text):
    try:
        questions.apply_reply(ctx, text)
    except (FlowStop, RuntimeError) as exc:
        return repr(exc)
    return ""


def test_split_words_grant_nothing():
    words = "yes, release it"
    weak = {"edits": [{"file": "tests/test_old.py", "verdict": "weakens", "reason": "drops an assert"}]}
    cases = (
        ("edits", "apply", {"edits": [{"file": "tests/test_old.py", "why": "rename helper"}]},
         [call("implementer", "test-edits", old="def test_old():\n    assert 1 == 1\n"),
          {"role": "edit_judge", "output": weak}, call("implementer", "unit-u1", src="x = 1\n")]),
        ("judge", "apply", {"tests": "false"},
         [call("implementer", "unit-u1", src="x = 1\n"),
          {"role": "judge", "output": {"verdict": "test_wrong", "reason": "too strict", "edit_weakens": True,
                                       "test_edit": "drop it"}}]),
        ("blocked", "release", {"fast": "false"},
         [call("implementer", "unit-u1", src="x = 1\n"),
          call("fixer", "fix-r1", {"status": "blocked", "summary": "could not", "blocked": {
              "reason": "The error is in a spec test.", "needs": "other_file",
              "what": "cannot edit tests/test_a.py"}})]),
    )
    for issue, (name, option, settings, calls) in enumerate(cases, 1):
        ctx, clone = box(issue, calls, **settings)
        run_stage(ctx)
        asked = open_cards(ctx)
        h.test_result("setup: the %s card is open" % name, len(asked) == 1, repr(asked))
        if len(asked) != 1:
            continue
        qid = asked[0]["id"]
        with open(os.environ["FLOW3_FAKE_SCRIPT"], "w") as fh:
            json.dump({"calls": [{"role": "voice", "output": {
                "answers": [{"question_id": qid, "text_verbatim": words, "confidence": "high"}],
                "directions": [], "unplaced": []}}, call("implementer", "unit-u1", src="x = 2\n")],
                "default": {"output": DONE}}, fh)
        Path(os.environ["FLOW3_FAKE_SCRIPT"] + ".consumed").unlink()
        reader(option)
        error = reply(ctx, words)
        cards = open_cards(ctx)
        follow = [c for c in cards if qid in (c["id"], c.get("followup_of"))]
        h.test_result("T10: typed words on the %s card raise a follow-up offering go_ahead" % name,
                      len(follow) == 1 and "go_ahead" in [o["id"] for o in follow[0]["options"]],
                      "%s %r" % (error, cards))
        unchanged = all((clone / rel).read_text() == text for rel, text in FILES.items())
        h.test_result("T10: typed words on the %s card release nothing and apply no edit" % name,
                      not error and unchanged and work.released_paths(ctx.flow) == []
                      and not work.resume_release_active(ctx.flow), error)
        if name == "edits" and follow:
            error = reply(ctx, "%s: go_ahead" % follow[0]["id"])
            kind, stopped = run_stage(ctx)
            edits = ctx.flow.data("implement").get("test_edits") or []
            h.test_result("T10: go_ahead carries on without applying the edit",
                          not error and kind == "done" and not any(e.get("applied") for e in edits)
                          and (clone / "tests/test_old.py").read_text() == FILES["tests/test_old.py"],
                          "%s %s %s %r" % (error, kind, stopped, edits))


def test_follow_up_doubt_after_a_typed_answer():
    words = "use the otter queue"

    def asks(label, qid, question):
        q = {"id": qid, "question": question, "context": "Working on src/a.py.", "kind": "risk", "reversible": True,
             "risk": "A wrong choice breaks callers.", "recommended": "a",
             "options": [{"id": "a", "label": "A", "consequence": "Uses A."},
                         {"id": "b", "label": "B", "consequence": "Uses B."}]}
        return call("implementer", label, {"status": "needs_answers", "summary": "asked", "questions": [q]})

    ctx, _ = box(9, [asks("unit-u1", "q-park", "Which queue?"),
                     asks("unit-u1-answers", "q-doubt", "You said '%s'. Retries too?" % words)])
    run_stage(ctx)
    reader("")
    error = reply(ctx, "q-park (own words): " + words)
    kind, stopped = run_stage(ctx)
    cards = open_cards(ctx)
    h.test_result("T15: a doubt quoting the typed words becomes a new card for the person",
                  kind == "needs_human" and [c["id"] for c in cards] == ["q-doubt"] and words in json.dumps(cards),
                  "%s %s %s %r" % (error, kind, stopped, cards))
    try:
        answer = questions.Answer(question_id="q-park", option_id="", text=words, source="human", free_text=True,
                                  entry="marked")
        lines = questions.answers_for_prompt({"q-park": answer}).splitlines()
    except TypeError as exc:
        lines = [repr(exc)]
    labelled = any("decision" in line.lower() and words in " ".join(lines[i:i + 2]) for i, line in enumerate(lines))
    h.test_result("T15: the prompt labels the typed words as the decision", labelled, repr(lines))


test_split_words_grant_nothing()
test_follow_up_doubt_after_a_typed_answer()
h.summarize_and_exit()
