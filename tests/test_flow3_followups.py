#!/usr/bin/env python3
"""#1290: the timing vocabulary, Tower's follow-up queue and the one path that files a finding, once."""

import _test_harness  # noqa: F401  (isolates direct runs)

import datetime
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-followups-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import detach, followups, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, StopInfo  # noqa: E402
from scripts.flow3.followup_match import Candidate, Marker, render_marker  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.flow3.steps import common, review, review_merge, review_route  # noqa: E402

h = Harness("Flow v3 follow-ups: timing, queue and filing once")
NOW = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)


def rows(repo):
    return {r["issue"]: r for r in tickets.load(repo)}


# --- vocabulary
h.test_result("each filing option has its timing, the others none",
              [common.timing_of(o) for o in ("file_start", "file_blocked", "file_it", "fix", "leave_it")]
              == ["now", "blocked", "later", None, None], "")

# --- queue_followup
q = tickets.queue_followup
h.test_result("a new issue is queued with nothing to wait for", q("a", 11, "T").state == "queued"
              and rows("a")[11]["requires"] == [] and rows("a")[11]["state"] == "queued", repr(rows("a")))
q("a", 12, "T", 7)
q("a", 12, "T", 7)
h.test_result("a blocker is recorded once, also when asked twice",
              [r["requires"] for r in tickets.load("a") if r["issue"] == 12] == [[7]], repr(rows("a")))
tickets.add("a", 13, "T", requires=[5])
q("a", 13, "T", 7)
h.test_result("a blocker is added to what the issue already waits for", sorted(rows("a")[13]["requires"]) == [5, 7],
              repr(rows("a")[13]))
tickets.add("a", 14, "T")
tickets.mark_launched("a", 14, NOW)
tickets.add("a", 7, "this", requires=[15])
tickets.add("a", 15, "T")
before = rows("a")
got = [q("a", n, "T", 7).state for n in (14, 15, 7)]
h.test_result("a running issue, a loop and itself cannot be blocked, and nothing is written",
              got == ["cannot_block"] * 3 and rows("a") == before, repr(got))
tickets.add("a", 16, "T")
for _ in range(tickets.MAX_LAUNCH_ATTEMPTS):
    tickets.launch_failed("a", 16, "boom", NOW)
failed_state = rows("a")[16]["state"]
q("a", 16, "T")
h.test_result("an issue whose launches failed is queued again",
              failed_state == "launch_failed" and rows("a")[16]["state"] == "queued", repr(rows("a")[16]))
tickets.add("a", 17, "E", kind="epic")
h.test_result("an epic is not queued to run", q("a", 17, "E").state == "epic", "")

# A finished split parent is stopped for good: it is refused with the Start words, not as running.
FlowDir.create("f-split", 20, "T", TMP).set_flow_state(
    FlowState(stage="plan", status="stopped",
              stop=StopInfo(cls="split", reason="r", stage="plan", evidence=None, tried=(), resume_command="resume")))
got = q("f-split", 20, "T")
h.test_result("queue_followup refuses a finished split with the Start words",
              got.state == "already_running" and got.message == "#20 was split; press Start on its card in Tower",
              repr(got))
got = q("f-split", 20, "T", 7)
h.test_result("queue_followup refuses a blocker on a finished split with the Start words",
              got.state == "cannot_block" and got.message == "#20 was split; press Start on its card in Tower, "
              "so it could not be blocked by #7", repr(got))

# --- file_and_queue
launched = []
detach.launch_detached = lambda *a, **k: launched.append(a)  # type: ignore[assignment]
followups.tower_live = lambda repo: True  # type: ignore[assignment]
followups.flow_record.journal = lambda flow, line: None  # type: ignore[assignment]
review_route.note_recurrence = lambda *a, **k: None  # type: ignore[assignment]
MARK = render_marker(Marker(key="k1", flow="f", pr=None, severity="low", files=("a.py",)))


class Provider:
    def __init__(self):
        self.issues, self.fail, self.list_fails = [], False, False

    def create_issue(self, title, body):
        if self.fail:
            raise ProviderError("offline")
        self.issues.append(Candidate(100 + len(self.issues), title, body))
        return self.issues[-1].number

    def list_recent_issues(self, limit):
        if self.list_fails:
            raise ProviderError("no listing")
        return list(self.issues)


def setup(repo):
    flow = SimpleNamespace(path=TMP / repo, get=lambda key: None, event=lambda *a, **k: None, load=lambda: {})
    return SimpleNamespace(repo=repo, issue=7, repo_root=TMP, provider=Provider(), flow=flow)


def finding(match=followups.NO_MATCH):
    return followups.Finding("f1", "k1", "Title", "Body", MARK, "a finding", lambda: match)


def file(ctx, timing, rec=None, match=followups.NO_MATCH):
    rec = {} if rec is None else rec
    return followups.file_and_queue(ctx, rec, finding(match), timing, lambda: None), rec


for timing, want in (("later", None), ("now", []), ("blocked", [7])):
    ctx = setup("t-" + timing)
    out, _ = file(ctx, timing)
    row = rows(ctx.repo).get(100)
    h.test_result("%s files one issue and queues it as asked" % timing,
                  out.ok and len(ctx.provider.issues) == 1 and (row and row["requires"]) == want, repr((out, row)))
    h.test_result("%s: the body names the blocker only when blocked" % timing,
                  ("Blocked by #7" in ctx.provider.issues[0].body) == (timing == "blocked"), ctx.provider.issues[0].body)

ctx = setup("match")
out, rec = file(ctx, "now", match=followups.Match(issue=42, how="exact"))
h.test_result("a finding already tracked files nothing and queues the issue that tracks it",
              ctx.provider.issues == [] and out.issue == 42 and rows("match")[42]["state"] == "queued", repr(out))
ctx = setup("near")
out, _ = file(ctx, "later", match=followups.Match(look_alikes=((9, "Close"),)))
h.test_result("a look-alike is named and a new issue is filed", out.issue == 100 and "#9 (Close)" in out.line, out.line)

ctx = setup("crash")
OWN = render_marker(Marker(key="k1", flow="crash", pr=None, severity="low", files=("a.py",)))
ctx.provider.create_issue("Title", "Body\n\n" + OWN)  # created, then the run died before saving the number
ctx.provider.list_fails = True
out, rec = file(ctx, "blocked", {"intent": "file"})
h.test_result("after a crash, a listing that fails files nothing",
              not out.ok and len(ctx.provider.issues) == 1 and rows("crash") == {}, repr(out))
ctx.provider.list_fails = False
out, rec = file(ctx, "blocked", rec)
h.test_result("after a crash, the issue already created is used, not filed again",
              out.ok and out.issue == 100 and len(ctx.provider.issues) == 1 and rows("crash")[100]["requires"] == [7],
              repr(out))

ctx = setup("other-flow")
ctx.provider.create_issue("Title", "Body\n\n" + MARK)  # the same key, filed by another flow
out, rec = file(ctx, "later", {"intent": "file"})
h.test_result("after a crash, another flow's issue with the same key is not taken as ours",
              out.ok and out.issue == 101 and len(ctx.provider.issues) == 2, repr(out))

ctx = setup("fail")
ctx.provider.fail = True
out, rec = file(ctx, "now")
h.test_result("a failed filing queues nothing and names the kept draft",
              not out.ok and rows("fail") == {} and out.draft and out.draft in out.line and Path(out.draft).is_file(),
              repr(out))
ctx.provider.fail = False
out, rec = file(ctx, "now", rec)
h.test_result("a retry files it and clears the failure", out.ok and "error" not in rec and rows("fail")[100], repr(rec))

followups.tower_live = lambda repo: False  # type: ignore[assignment]
out, _ = file(setup("off"), "now")
h.test_result("with Tower off the outcome says so", "Tower is not running" in out.line, out.line)
h.test_result("nothing here launches a flow", launched == [], repr(launched))


# --- review deferral cards
def card(scope, fid="f1", rec="file_start"):
    item = {"finding_id": fid, "kind": "beyond_ticket", "scope": scope, "reason": "r", "recommended": rec}
    f = {"id": fid, "title": "T " + fid, "file": "a.py", "severity": "MEDIUM", "fix": "do it", "lens": "bugs"}
    return dict(review._deferral_question(item, f, 7), id=fid), f, ["a.py"]


def ids(question):
    return [o["id"] for o in question["options"]]


h.test_result("a finding outside the ticket offers all five choices in order",
              ids(card("beyond")[0]) == ["fix", "file_start", "file_blocked", "file_it", "leave_it"], "")
h.test_result("a finding in this ticket's own change is not offered start now",
              ids(card("own_change")[0]) == ["fix", "file_blocked", "file_it", "leave_it"], "")
mixed = review_merge.merge_question([card("beyond"), card("own_change", "f2")])
h.test_result("a grouped card with one own-change finding has no start now, and never recommends it",
              "file_start" not in ids(mixed) and mixed.get("recommended") in ids(mixed) + ["", None], repr(mixed))
three = review_merge.merge_question([card("beyond", "f%d" % n) for n in (1, 2, 3)])
h.test_result("a grouped card says how many issues each filing choice files",
              ["(3 issues)" in o["label"] for o in three["options"]] == [False, True, True, True, False, False],
              repr([o["label"] for o in three["options"]]))

h.summarize_and_exit()
