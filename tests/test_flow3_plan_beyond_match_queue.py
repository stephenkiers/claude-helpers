#!/usr/bin/env python3
"""#1485: a plan card queues an issue only when it is surely the same problem; a title-only match is named and left
unqueued, and the plan record says so when a queueing was refused."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-plan-match-queue-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _template_repo import seeded_repo  # noqa: E402
from _test_harness import Harness  # noqa: E402
from scripts.flow3 import context, repoconfig, tickets  # noqa: E402
from scripts.flow3.followup_match import Marker, finding_key, render_marker  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan_beyond as pb  # noqa: E402
from scripts.flow3.steps import review_route as rr  # noqa: E402

h = Harness("Flow v3 plan cards queue only a sure match")

# one sandbox for every case: the ticket is issue 101 on a local-provider repo
N, ORIGIN, CLONE = 101, TMP / "o.git", TMP / "c"
seeded_repo(TMP, ORIGIN, CLONE, {"README.md": "hi\n"})
cfg = repoconfig.external_config_file(CLONE)
cfg.parent.mkdir(parents=True, exist_ok=True)
cfg.write_text("provider: local\ncheck: {full: 'true'}\n")
ISSUES = ORIGIN / "flow3" / "issues"
ISSUES.mkdir(parents=True)
(ISSUES / ("%d.md" % N)).write_text("# Ticket\n\nBody.\n")
REPO = repoconfig.repo_name(CLONE)
flow = FlowDir.create(REPO, N, "Ticket", CLONE)
flow.set("worktree", str(CLONE))
flow.set("base", "main")
ctx = context.build(flow)
rr.questions.model_call = lambda _ctx, _spec: SimpleNamespace(output={"issue": 0})

TITLE, FILE = "Cache key ignores the locale", "src/k.py"
B = {"finding": "The key has no locale.", "where": FILE, "issue_title": TITLE, "issue_body": "Add the locale.",
     "raised_by": ["L"], "severity": "medium"}
CHOICE = {"now": "file_start", "blocked": "file_blocked"}


def card(title, body, timing):
    """File one plan card against a fresh open issue; (that issue, data, issues created, queue before, after)."""
    for p in ISSUES.glob("*.md"):  # numbers are never reused, so the queue cannot hide a wrong queueing
        if p.stem != str(N):
            p.with_suffix(".closed").write_text("")
    pre = ctx.provider.create_issue(title, body)
    d = {"beyond_out": {"B1": {"choice": CHOICE[timing]}}}
    count, queue = len(list(ISSUES.glob("*.md"))), tickets.load(REPO)
    pb.file_followup(ctx, d, "B1", dict(B), lambda _d: None, "why", timing=timing)
    return pre, d, len(list(ISSUES.glob("*.md"))) - count, queue, tickets.load(REPO)


# T2: an equal title with no marker is only a likely match
for timing in ("now", "blocked"):
    pre, d, created, before, after = card(TITLE, "Written by a person, no marker.", timing)
    text = pb.outcome_text(d, "B1")
    h.test_result("T2 %s: a title-only match is named, neither filed nor queued" % timing,
                  created == 0 and before == after and "not queued" in text
                  and "likely already tracked as #%d (title match), not filed" % pre in text,
                  repr((created, before, after, text)))

# T17 (control): the marker carries the finding's key, so the issue is queued
for timing in ("now", "blocked"):
    marker = render_marker(Marker(finding_key(FILE, TITLE), "", None, "", ()))
    pre, d, created, before, after = card("Some other words", marker, timing)
    added = [r["issue"] for r in after if r not in before]
    text = pb.outcome_text(d, "B1")
    h.test_result("T17 %s: the issue with the card's key is queued and nothing is filed" % timing,
                  created == 0 and added == [pre] and "already tracked as #%d" % pre in text
                  and "not queued" not in text, repr((created, added, text)))

# T12: a sure match Tower refused to queue
for timing, state, message in (
        ("now", "epic", "#42 is an epic; it does not run by itself"),
        ("now", "done", "#42 is already done"),
        ("blocked", "cannot_block", "#42 is already done, so it could not be blocked by #101"),
        ("blocked", "cannot_block", "#42 cannot be blocked by itself")):
    d = {"beyond_out": {"B1": {"choice": CHOICE[timing]}},
         "filed": {"B1": {"issue": 42, "title": TITLE, "matched": True,
                          "queue": {"timing": timing, "state": state, "requires": [], "message": message}}}}
    text = pb.outcome_text(d, "B1")
    h.test_result("T12 %s: %s says not queued" % (state, message),
                  "already tracked as #42" in text and "not queued" in text and message in text, text)

h.summarize_and_exit()
