#!/usr/bin/env python3
"""#1485: a card queues an issue only when it is surely the same problem; a title-only or duplicate match is named
and left unqueued."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-match-queue-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _template_repo import seeded_repo  # noqa: E402
from _test_harness import Harness  # noqa: E402
from scripts.flow3 import context, repoconfig, tickets  # noqa: E402
from scripts.flow3.followup_match import Candidate, Marker, finding_key, render_marker  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import review_route as rr  # noqa: E402

h = Harness("Flow v3 title-only and duplicate matches are not queued")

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

judge = {"issue": 0, "calls": 0}


def scripted_judge(_ctx, spec):
    judge["calls"] += 1
    return SimpleNamespace(output={"issue": judge["issue"]})


rr.questions.model_call = scripted_judge

TITLE, FILE = "Cache key ignores the locale", "src/k.py"
KEY = finding_key(FILE, TITLE)


def fresh():
    """Close earlier cases' issues; numbers are never reused, so the queue cannot hide a wrong queueing."""
    for p in ISSUES.glob("*.md"):
        if p.stem != str(N):
            p.with_suffix(".closed").write_text("")
    judge.update(issue=0, calls=0)


def count():
    return len(list(ISSUES.glob("*.md")))


def card(cur, fid, timing, title=TITLE, file=FILE, reason="later"):
    """File one card; (outcome, its record, issues created, queue before, queue after)."""
    f = {"id": fid, "title": title, "file": file, "severity": "medium", "lens": "L", "detail": "d"}
    issues, queue = count(), tickets.load(REPO)
    out = rr.file_deferral(ctx, cur, {"finding_id": fid, "deferral": {"reason": reason}}, f, lambda _phase: None,
                           timing)
    return out, cur["filed"][fid], count() - issues, queue, tickets.load(REPO)


def refused(got, number, *words):
    out, rec, created, before, after = got
    return (created == 0 and before == after and out.ok and out.issue == number
            and (rec.get("queue") or {}).get("state") == "unseen"
            and all(w in out.line for w in ("#%d" % number, "not queued") + words))


# T1, T3: an equal title, and a close title the judge picks
for name, title, judged in (("T1 equal title", TITLE, False), ("T3 judged title", "cache key ignores locale!", True)):
    for timing in ("now", "blocked"):
        fresh()
        pre = ctx.provider.create_issue(title, "Written by a person, no marker.")
        judge["issue"] = pre if judged else 0
        got = card({}, "r0-1", timing)
        h.test_result("%s, %s: named but neither filed nor queued" % (name, timing),
                      refused(got, pre, "title match") and got[1].get("matched") == "likely"
                      and (not judged or judge["calls"] == 1), repr(got))

# T4: the marker's issue is queued, even when the card says it duplicates another
for reason in ("later", "Same as r0-1"):
    fresh()
    pre = ctx.provider.create_issue("Some other words", render_marker(Marker(KEY, "", None, "", ())))
    other = ctx.provider.create_issue("Other thing", "Body.")
    cur = {"filed": {"r0-1": {"issue": other, "title": "Other thing", "key": finding_key("src/o.py", "Other thing")}}}
    out, rec, created, before, after = card(cur, "r0-2", "now", reason=reason)
    added = [r["issue"] for r in after if r not in before]
    h.test_result("T4 (%s): the issue with the card's key is queued and nothing is filed" % reason,
                  out.ok and out.issue == pre and created == 0 and added == [pre], repr((out, added)))

# T6, T7: a card that says it duplicates r0-1, which this flow filed or only matched by title
for name, extra, words in (("T6 filed", {}, ("r0-1",)),
                           ("T7 title-only", {"matched": "likely"}, ("title match", "it duplicates r0-1"))):
    for timing in ("now", "blocked"):
        fresh()
        pre = ctx.provider.create_issue("Other thing", "Body.")
        cur = {"filed": {"r0-1": dict(extra, issue=pre, title="Other thing",
                                      key=finding_key("src/o.py", "Other thing"))}}
        got = card(cur, "r0-2", timing, reason="Same as r0-1")
        h.test_result("%s duplicate, %s: nothing is filed or queued" % (name, timing),
                      refused(got, pre, *words) and got[1].get("duplicates") == "r0-1"
                      and (not extra or got[1].get("matched") == "likely"), repr(got))

# T8: a guessed match keeps its kind when reused
F = {"id": "r0-2", "file": FILE, "title": TITLE, "detail": "d"}
for name, extra, refs, how in (("a title-only record", {"matched": "likely"}, (), "likely"),
                               ("a duplicate record", {"matched": True, "duplicates": "r0-0"}, (), "dup"),
                               ("this flow's filing", {}, (), "exact"),
                               ("this flow's filing, also referred to", {}, ("r0-1",), "exact")):
    cur = {"filed": {"r0-1": dict(extra, issue=5, title=TITLE, key=KEY)}}
    match = rr.search(ctx, F, [], cur, found=[], issues=[], fid="r0-2", refs=refs)
    h.test_result("T8 search: %s is %s" % (name, how), (match.issue, match.how) == (5, how), repr(match))

# T8b: two guessed records on one issue: the kind comes from the record that matched this finding
OTHER = finding_key("src/o.py", "Other thing")
for name, cur, how, dups, score in (
        ("this finding's title match, then another finding's duplicate on the same issue",
         {"filed": {"r0-1": {"issue": 5, "title": TITLE, "key": KEY, "matched": "likely", "score": 0.9},
                    "r0-9": {"issue": 5, "title": "Other thing", "key": OTHER, "matched": True,
                             "duplicates": "r0-7"}}}, "likely", "", 0.9),
        ("this finding's duplicate, then another finding's title match on the same issue",
         {"filed": {"r0-1": {"issue": 5, "title": TITLE, "key": KEY, "matched": True, "duplicates": "r0-0"},
                    "r0-9": {"issue": 5, "title": "Other thing", "key": OTHER, "matched": "likely",
                             "score": 0.7}}}, "dup", "r0-0", 0.0)):
    match = rr.search(ctx, F, [], cur, found=[], issues=[], fid="r0-2")
    h.test_result("T8 search, two records on one issue: %s" % name,
                  (match.issue, match.how, match.duplicates, match.score) == (5, how, dups, score), repr(match))

# T8c: an open follow-up with this finding's marker beats an earlier title-only record on another issue
cur = {"filed": {"r0-1": {"issue": 5, "title": TITLE, "key": KEY, "matched": "likely", "score": 0.9}}}
match = rr.search(ctx, F, [], cur, found=[Candidate(6, TITLE, render_marker(Marker(KEY, "", None, "", ())))],
                  issues=[], fid="r0-2")
h.test_result("T8 search: an exact open follow-up wins over an earlier title match",
              (match.issue, match.how) == (6, "exact"), repr(match))

# T9: stopped between saving the match and the queue result
fresh()
pre = ctx.provider.create_issue(TITLE, "Body.")
cur = {"filed": {"r0-1": {"issue": pre, "matched": "likely", "score": 1.0, "title": TITLE, "key": KEY,
                          "timing": "now", "look_alikes": []}}}
searched = []
real_search = rr.search
rr.search = lambda *a, **k: searched.append(1) or real_search(*a, **k)
try:
    got = card(cur, "r0-1", "now")
finally:
    rr.search = real_search
h.test_result("T9: a saved title-only match is refused on the next run, without searching",
              refused(got, pre, "title match") and searched == [], repr((got, searched)))

# T10: the title match is this ticket itself
for timing in ("now", "blocked"):
    fresh()
    out, rec, created, before, after = card({}, "r0-1", timing, title="Ticket")
    h.test_result("T10 %s: this ticket is not queued, and the person is not told to queue it" % timing,
                  created == 0 and before == after and out.issue == N and "not queued" in out.line
                  and "this ticket" in out.line and "queue it" not in out.line, out.line)

h.summarize_and_exit()
