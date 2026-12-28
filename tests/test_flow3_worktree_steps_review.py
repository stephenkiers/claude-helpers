#!/usr/bin/env python3
"""Regression tests for the worktree stage's human-steps review fixes: a real `derive` result through the stage,
the 'don't build' record and the steps record. The model's answer is fixed; no network."""

import _test_harness  # noqa: F401  (isolates direct runs)

import itertools
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-wt-steps-review-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, human_steps as hs, record, repoconfig, suitability  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 worktree: human steps review fixes")

YAML = 'provider: "local"\ncheck:\n  full: "true"\n'
ORIGIN, CLONE = TMP / "origin.git", TMP / "proj"
seeded_repo(TMP, ORIGIN, CLONE, {".claude/flow.yaml": YAML}, set_head=True)
repoconfig.external_config_file(CLONE).parent.mkdir(parents=True, exist_ok=True)
repoconfig.external_config_file(CLONE).write_text(YAML)
ISSUES = ORIGIN / "flow3" / "issues"
ISSUES.mkdir(parents=True)
REPO = repoconfig.repo_name(CLONE)
NOW = "2026-12-26T10:00:00+00:00"

ANSWER = [{"ticket_kind": "build", "reason": "Because."}]
suitability.judge = lambda ctx, text, truncated, note="", listed=0: suitability.derive(ANSWER[0])
_numbers = itertools.count(10)


def check(name, ok, detail=""):
    h.test_result(name, bool(ok), str(detail))


def ticket(body, pending=True):
    n = next(_numbers)
    (ISSUES / ("%d.md" % n)).write_text("# Ticket %d\n\n%s" % (n, body))
    FlowDir.create(REPO, n, "Ticket %d" % n, CLONE, data=suitability.pending_record() if pending else None)
    return n


def flow(n):
    return FlowDir.find(REPO, n)


def run(n):
    try:
        return worktree.run(context.build(flow(n)))
    except FlowStop as exc:
        return exc


def found_steps_reach_the_panel():
    ANSWER[0] = {"ticket_kind": "mixed", "reason": "Both.", "steps": [
        {"do": "Rotate the key", "bring_back": "the new key id", "when": "before_merge"},
        {"do": "Buy the domain", "bring_back": "", "when": "before_build"}]}
    n = ticket("Wire up payments.")
    result = run(n)
    proposal = hs.load(flow(n)).proposal or {}
    got = [(f["text"], f["asks"], f["when"]) for f in proposal.get("found", [])]
    check("found steps keep their exact text, bring-back and timing",
          getattr(result, "kind", "") == "needs_human"
          and got == [("Rotate the key", "the new key id", "before_merge"),
                      ("Buy the domain", None, "before_build")], (result, got))


def more_is_kept():
    ANSWER[0] = {"ticket_kind": "mixed", "reason": "Both.", "steps": [{"do": "Step %d" % i} for i in range(6)]}
    n = ticket("Wire up payments.")
    run(n)
    check("a six-step answer says there are more", (hs.load(flow(n)).proposal or {}).get("more") is True,
          hs.load(flow(n)).proposal)
    stored = suitability.read(flow(n)) or {}
    check("'more' survives the stored record", worktree._judgement_of(stored).more is True, stored)


def card_lists_step_text():
    j = suitability.derive({"ticket_kind": "mixed", "reason": "r", "steps": [{"do": "Rotate the key"}]})
    card = worktree._check_card(SimpleNamespace(flow=flow(ticket("Text.")), issue=1), j)
    check("the card lists each step's words", "- Rotate the key" in card["why"] and "{" not in card["why"],
          card["why"])


def checklist_only_dont_build():
    n = ticket("## Human steps\n- [ ] Sign the form\n", pending=False)
    run(n)
    hs.confirm(flow(n), [], "dont_build")
    result = run(n)
    stored = suitability.read(flow(n)) or {}
    view = record.not_fit_view(flow(n)) or {}
    check("'Don't build' on a checklist-only ticket reads back as declined",
          getattr(result, "cls", "") == "not_fit" and stored.get("verdict") == "not_fit"
          and view.get("state") == "declined", (result, stored, view))


def steps_only_record():
    n = ticket("## Human steps\n- [ ] Create the project\n  Bring back: the ID\n- [ ] Sign the form\n", pending=False)
    run(n)
    hs.confirm(flow(n), [], "steps_only")
    first, second = hs.load(flow(n)).steps
    hs.complete(flow(n), first.id, "proj-alpha-123456", now=NOW)
    hs.drop(flow(n), second.id, "handled elsewhere", now=NOW)
    result = run(n)
    written = "\n".join(p.read_text(errors="replace") for p in flow(n).path.rglob("*.md"))
    check("the finished steps-only record holds status, reason and who, never the result",
          getattr(result, "kind", "") == "done" and "via person" in written and "handled elsewhere" in written
          and "proj-alpha-123456" not in written, (result, written[-600:]))


for scenario in (found_steps_reach_the_panel, more_is_kept, card_lists_step_text, checklist_only_dont_build,
                 steps_only_record):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenarios
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
