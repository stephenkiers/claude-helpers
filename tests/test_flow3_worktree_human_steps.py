#!/usr/bin/env python3
"""Tests for the worktree stage on tickets with human steps. One sandbox repo, a new ticket per case; the
suitability model call is replaced by a fixed judgement."""

import _test_harness  # noqa: F401  (isolates direct runs)

import itertools
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-wt-steps-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, gitops, human_steps as hs, repoconfig, suitability  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 worktree: human steps")

YAML = 'provider: "local"\ncheck:\n  full: "true"\n'
ORIGIN, CLONE = TMP / "origin.git", TMP / "proj"
seeded_repo(TMP, ORIGIN, CLONE, {".claude/flow.yaml": YAML}, set_head=True)
repoconfig.external_config_file(CLONE).parent.mkdir(parents=True, exist_ok=True)
repoconfig.external_config_file(CLONE).write_text(YAML)
ISSUES = ORIGIN / "flow3" / "issues"
ISSUES.mkdir(parents=True)
REPO = repoconfig.repo_name(CLONE)

NOW = "2026-12-26T10:00:00+00:00"
CHECKLIST = "## Human steps\n- [ ] Create the project\n- [ ] Register the domain\n- [ ] Sign the form\n"
WITH_TEXT = "Wire up payments for the app.\n\n" + CHECKLIST
WITH_MERGE = CHECKLIST + "- [ ] Turn on billing (before merge)\n"
ONLY_MERGE = "## Human steps\n- [ ] Turn on billing (before merge)\n"

BUILD = suitability.Judgement("fit", "build", "Because.", (), "")
ERRAND = suitability.Judgement("not_fit", "human_action", "Because.", (), "")
UNSURE = suitability.Judgement("unsure", None, "Because.", (), "model")
ANSWER = [BUILD]
suitability.judge = lambda ctx, text, truncated, note="", listed=0: ANSWER[0]

FETCHES = []
_real_fetch = gitops.fetch
gitops.fetch = lambda *a, **k: FETCHES.append(a) or _real_fetch(*a, **k)

_numbers = itertools.count(10)


def ticket(body, judged=None):
    """A new issue and its flow; `judged` is the check's answer, None for a flow with no suitability record."""
    n = next(_numbers)
    (ISSUES / ("%d.md" % n)).write_text("# Ticket %d\n\n%s" % (n, body))
    FlowDir.create(REPO, n, "Ticket %d" % n, CLONE, data=suitability.pending_record() if judged else None)
    ANSWER[0] = judged or BUILD
    return n


def flow(n):
    return FlowDir.find(REPO, n)


def run(n, close=None):
    """One pass of the stage: the StageResult, or the FlowStop it raised."""
    ctx = context.build(flow(n))
    if close:
        ctx.provider.close_issue = close
    FETCHES.clear()
    try:
        return worktree.run(ctx)
    except FlowStop as exc:
        return exc


def waits(n, result):
    """Parked for a human: nothing fetched, no worktree, the issue still open."""
    return (getattr(result, "kind", "") == "needs_human" and not FETCHES and not flow(n).get("worktree")
            and not closed(n))


def panel(n):
    return hs.load(flow(n)).proposal is not None


def closed(n):
    return (ISSUES / ("%d.closed" % n)).exists()


def built(n, result):
    path = flow(n).get("worktree")
    return (getattr(result, "kind", "") == "done" and not result.info.get("steps_only")
            and bool(path) and Path(str(path)).is_dir())


def not_fit(n, result):
    return getattr(result, "cls", "") == "not_fit" and not flow(n).get("worktree")


def finish(n):
    for step in hs.load(flow(n)).steps:
        hs.complete(flow(n), step.id, None, now=NOW)


def confirmed(body, build):
    """A ticket whose panel was shown and answered."""
    n = ticket(body)
    run(n)
    hs.confirm(flow(n), [], build)
    return n


def test_building_tickets():
    for judged in (BUILD, None):
        n = ticket(WITH_TEXT, judged)
        result = run(n)
        h.test_result("T15 three open steps wait (record: %s)" % bool(judged),
                      waits(n, result) and len(hs.load(flow(n)).steps) == 3, result)
        finish(n)
        result = run(n)
        h.test_result("T15 all done makes the worktree (record: %s)" % bool(judged), built(n, result), result)

    n = ticket(WITH_TEXT, ERRAND)
    result = run(n)
    h.test_result("T16 listed steps on a human_action ticket show the panel, not not_fit",
                  waits(n, result) and panel(n), result)
    for name, judged in (("build", BUILD), ("unsure", UNSURE), ("no record", None)):
        n = ticket(CHECKLIST, judged)
        result = run(n)
        h.test_result("T16 checklist only shows the panel (%s)" % name, waits(n, result) and panel(n), result)

    n = ticket(WITH_TEXT, ERRAND)
    run(n)
    hs.confirm(flow(n), [], "build")
    result = run(n)
    h.test_result("T17 same text after confirm does not ask again", waits(n, result) and not panel(n), result)
    finish(n)
    result = run(n)
    h.test_result("T17 'build' with all done makes the worktree", built(n, result), result)

    n = ticket(WITH_TEXT, ERRAND)
    run(n)
    hs.confirm(flow(n), [], "dont_build")
    for attempt in ("first", "second"):
        result = run(n)
        h.test_result("T17 'dont_build' stops as not_fit on the %s run" % attempt, not_fit(n, result), result)


def test_steps_only_tickets():
    n = confirmed(CHECKLIST, "steps_only")
    finish(n)

    def fail(number):
        raise ProviderError("cannot close")

    result = run(n, close=fail)
    h.test_result("T18 a failed close is a resumable stop",
                  isinstance(result, FlowStop) and result.resumable and not closed(n)
                  and not flow(n).get("worktree"), result)
    result = run(n)
    h.test_result("T18 steps done closes the issue and is done with steps_only, no worktree",
                  getattr(result, "kind", "") == "done" and result.info.get("steps_only") is True
                  and closed(n) and not flow(n).get("worktree"), result)

    n = confirmed(WITH_MERGE, "steps_only")
    for step in hs.load(flow(n)).steps:
        if step.when == "before_build":
            hs.complete(flow(n), step.id, None, now=NOW)
    result = run(n)
    h.test_result("T18 an open before_merge step waits", waits(n, result), result)

    n = confirmed(ONLY_MERGE, "steps_only")
    result = run(n)
    h.test_result("T18 only before_merge steps wait", waits(n, result), result)

    n = confirmed(CHECKLIST, "steps_only")
    ids = [s.id for s in hs.load(flow(n)).steps]
    for step_id in ids:
        hs.drop(flow(n), step_id, "off", now=NOW, outcome="not_happening" if step_id == ids[-1] else None)
    result = run(n)
    h.test_result("T18 all dropped as not_happening stops without closing",
                  isinstance(result, FlowStop) and not closed(n) and not flow(n).get("worktree"), result)
    h.test_result("F66 that stop is a human stop, says no step was done, and is not resumable",
                  isinstance(result, FlowStop) and result.cls == "human" and not result.resumable
                  and "no step was done" in result.reason, result)


def comment_on(n):
    """Leave a comment on the ticket: its title and body stay the same."""
    import json
    (ISSUES / ("%d.comments.json" % n)).write_text(json.dumps([
        {"author": "someone", "association": "owner", "created": "2026-12-26T11:00:00Z", "body": "Any news on this?"}]))


def test_a_comment_does_not_undo_an_answer():
    # F11: the panel's fingerprint is the title and body only.
    n = confirmed(CHECKLIST, "steps_only")
    comment_on(n)
    finish(n)
    result = run(n)
    h.test_result("F11 a new comment does not ask the steps-only question again",
                  not panel(n) and getattr(result, "kind", "") == "done" and result.info.get("steps_only") is True,
                  result)

    n = ticket(WITH_TEXT, ERRAND)
    run(n)
    hs.confirm(flow(n), [], "dont_build")
    comment_on(n)
    result = run(n)
    h.test_result("F11 a new comment does not clear 'dont_build' (still a turned-down ticket)",
                  getattr(result, "cls", "") == "not_fit" and hs.load(flow(n)).build == "dont_build", result)

    n = ticket(WITH_TEXT, ERRAND)
    run(n)
    hs.confirm(flow(n), [], "build")
    comment_on(n)
    result = run(n)
    h.test_result("F11 a new comment does not show the panel again after 'build'",
                  waits(n, result) and not panel(n), result)

    n = confirmed(CHECKLIST, "steps_only")
    path = ISSUES / ("%d.md" % n)
    path.write_text(path.read_text().replace("## Human steps", "A new line in the body.\n\n## Human steps"))
    run(n)
    h.test_result("F11 a changed body still asks again", panel(n))


for scenario in (test_building_tickets, test_steps_only_tickets, test_a_comment_does_not_undo_an_answer):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenario
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
