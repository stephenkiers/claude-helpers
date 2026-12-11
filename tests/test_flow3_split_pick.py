#!/usr/bin/env python3
"""Tests for a unanimous panel that picks a non-recommended option: the pick is logged, never shown or applied.
No real model is called."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-split-pick-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(TMP / "fake-log.jsonl")
# Every model call fails, so an unexpected call is loud.
SCRIPT.write_text(json.dumps({"calls": [], "default": {"mode": "api_error", "status": 404}}))

from scripts.flow3 import consensus, context, principles, questions, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

EXPERTS = ("Alice", "Contrarian Carl", "Bob")


def sh(args, cwd):
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def make_ctx(issue, mode):
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    (clone / ".claude" / "flow.yaml").write_text(
        "provider: local\ncheck: {full: 'true'}\n"
        "questions: {trust: normal, panel_stances: true, consensus: %s}\n" % mode)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Split pick\n\nThe body.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Split pick", clone)
    return context.build(flow)


def question(qid):
    """Recommends a, while all three stance views favour b."""
    return {"id": qid, "question": "Question %s?" % qid, "context": "While editing src/mod.py the step hit %s." % qid,
            "options": [{"id": "a", "label": "Option A", "consequence": "A changes the module"},
                        {"id": "b", "label": "Option B", "consequence": "B adds a file"}],
            "recommended": "a", "kind": "architecture", "reversible": True, "themes": ["reuse"],
            "expert_views": [{"expert": n, "favours": "b", "why": "because", "criticisms": [], "origin": "stance"}
                             for n in EXPERTS]}


def resolve_not_held_out(ctx, q):
    """Resolve with the 1-in-8 hold-out off, so a missing marker is never down to the hold-out."""
    real = consensus.held_out
    consensus.held_out = lambda flow_name, qid: False
    try:
        return questions.resolve(ctx, "plan", [q])
    finally:
        consensus.held_out = real


def seats(*favours):
    return [consensus.Seat(name=n, key=n.lower(), origin="stance", live=True, favours=f,
                           is_carl=n == "Contrarian Carl")
            for n, f in zip(EXPERTS, favours)]


def evaluate(views):
    q = question("Q1")
    return consensus.evaluate("plan", q, {"recommended": "a"}, views, protected_hit=False, repaired=False)


def test_t13_unanimous_non_recommended_pick_is_reported_without_agreement():
    result = evaluate(seats("b", "b", "b"))

    assert result.split == "recommended_differs", result
    assert result.pick == "b", result
    assert result.agreement is None, result


def test_t13_not_unanimous_still_has_no_pick():
    result = evaluate(seats("b", "a", "b"))

    assert result.split == "not_unanimous", result
    assert result.pick is None, result


def test_t14_show_logs_the_split_pick_without_marking_the_card():
    ctx = make_ctx(1, "show")
    resolve_not_held_out(ctx, question("Q1"))
    batch = questions.open_batch(ctx.flow)

    assert "consensus" not in batch["cards"][0]
    assert "Panel agrees" not in questions.render_md(batch)

    questions.apply_reply(ctx, "Q1: b")

    rows = principles.read_decisions(ctx.repo)
    assert len(rows) == 1, rows
    assert rows[0]["consensus_pick"] == "b"
    assert rows[0]["consensus_split"] == "recommended_differs"
    assert rows[0]["consensus_shown"] is False


def test_t14_apply_leaves_the_split_question_to_the_human():
    ctx = make_ctx(2, "apply")

    auto, cards = resolve_not_held_out(ctx, question("Q1"))

    assert auto == {}
    assert [c["id"] for c in cards] == ["Q1"]
    assert principles.read_decisions(ctx.repo) == []
    batch = questions.open_batch(ctx.flow)
    assert batch["cards"][0]["status"] == "open"
    assert "Panel agrees" not in questions.render_md(batch)

    questions.apply_reply(ctx, "Q1: b")

    row = principles.read_decisions(ctx.repo)[0]
    assert row["source"] == "human"
    assert row["consensus_pick"] == "b"
    assert row["consensus_split"] == "recommended_differs"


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
