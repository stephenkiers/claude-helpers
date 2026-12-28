#!/usr/bin/env python3
"""#1485: a guessed match the person saw on the sign-off list is queued when they say "now", and an item settled from
a card keeps what kind of match it was and whether it was queued."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-signoff-match-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _template_repo import seeded_repo  # noqa: E402
from _test_harness import Harness  # noqa: E402
from scripts.flow3 import context, followups, record, repoconfig, signoff, tickets  # noqa: E402
from scripts.flow3.followup_match import finding_key  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import review_route as rr  # noqa: E402

h = Harness("Flow v3 sign-off list and title-only or duplicate matches")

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


def add_rec(fid, match=followups.NO_MATCH, **kw):
    """List one finding, as the stages do; the saved record (its `pending` is the listed item's id)."""
    rec = {}
    signoff.add(ctx, rec, followups.Finding(fid, "key-" + fid, "Title " + fid, "Body " + fid, "", "finding " + fid,
                                            lambda: match), lambda: None, source="review", **kw)
    return rec


def add(fid, match=followups.NO_MATCH, **kw):
    """List one finding, as the stages do; the listed item's id."""
    return add_rec(fid, match, **kw)["pending"]


def item(iid):
    return next(i for i in signoff.items(flow) if i["id"] == iid)


def queued():
    return {r["issue"] for r in tickets.load(REPO)}


def listed(fid, number, how, duplicates="", **kw):
    """An item listed for "now" that matched the open issue `number`."""
    (ISSUES / ("%d.md" % number)).write_text("# Old %d\n\nBody.\n" % number)
    return add(fid, followups.Match(number, how, duplicates=duplicates), recommended="now", **kw)


# T5: control, what the list showed is queued
CASES = (("likely", 201, 301, ""), ("dup", 202, 302, "r0-1"))
for how, number, _, duplicates in CASES:
    iid = listed("a-" + how, number, how, duplicates)
    lines = signoff.summary_lines(flow)
    want = ("likely already tracked as #%d (title match)" % number) if how == "likely" \
        else ("already tracked as #%d (it duplicates %s)" % (number, duplicates))
    row = next(r for r in signoff.public_rows(flow) if r["id"] == iid)
    h.test_result("T5: the list names a listed %s match before it is answered" % how,
                  any(want in ln for ln in lines) and row["matched"] == ("likely" if how == "likely" else True)
                  and row["duplicates"] == (duplicates or None), repr((lines, row)))
    res = signoff.apply(ctx, {iid: "now"})
    h.test_result("T5: a listed %s match answered now is queued" % how,
                  res[0].ok and number in queued() and item(iid)["status"] == "done", repr((res, queued())))

# An exact match keeps the plain wording
exact = listed("c-exact", 203, "exact")
h.test_result("T5: an exact match is listed as already tracked, with nothing added",
              "    already tracked as #203" in signoff.summary_lines(flow), repr(signoff.summary_lines(flow)))

real_queue = tickets.queue_followup


def broken(*_a, **_k):
    raise OSError("disk full")


for how, _, number, duplicates in CASES:
    iid = listed("b-" + how, number, how, duplicates)
    tickets.queue_followup = broken
    try:
        first = signoff.apply(ctx, {iid: "now"})
    finally:
        tickets.queue_followup = real_queue
    held = (not first[0].ok, number in queued(), item(iid)["status"])
    second = signoff.apply(ctx, {iid: "now"})
    h.test_result("T5: a listed %s match is queued on the second try after an OSError" % how,
                  held == (True, False, "failed") and second[0].ok and number in queued()
                  and item(iid)["status"] == "done", repr((first, second, queued())))

# T11: an item settled by a card filing
plain = add("plain")
signoff.close_as(flow, "key-plain", 76)
text = signoff.status_text(item(plain))
h.test_result("T11: without a filed record it still says already tracked",
              text == "already tracked as #76", text)

for name, number, extra, words in (("title-only", 77, {"matched": "likely"}, "title match"),
                                   ("duplicate", 78, {"matched": True, "duplicates": "r0-1"},
                                    "already tracked as #78")):
    iid = add(name)
    queue = {"timing": "now", "state": "unseen", "requires": [], "message": "#%d was not queued for you" % number}
    signoff.close_as(flow, "key-" + name, number, None, dict(extra, issue=number, queue=queue))
    row = item(iid)
    text = signoff.status_text(row)
    h.test_result("T11: a refused %s record settles the item and says it was not queued" % name,
                  row["status"] == "done" and row["issue"] == number and row["matched"] == extra["matched"]
                  and row.get("duplicates") == extra.get("duplicates") and row.get("queue") == queue
                  and words in text and "not queued" in text, repr((row, text)))
    # Listed again after it was settled: the record keeps the match kind and the duplicate it names
    again = add_rec(name)
    h.test_result("T11: listing the settled %s again keeps its match kind" % name,
                  again.get("matched") == extra["matched"] and again.get("duplicates") == extra.get("duplicates")
                  and again.get("issue") == number, repr(again))

# A settled item whose card's queueing raised says so, instead of looking queued
qe = add("queue-err")
signoff.close_as(flow, "key-queue-err", 79, None, {"issue": 79, "queue_error": "registry busy"})
text = signoff.status_text(item(qe))
h.test_result("T11: a settled item whose queueing failed says it was not queued, and why",
              item(qe)["status"] == "done" and "not queued" in text and "registry busy" in text, repr(text))

# A high review item settled from the list with a title-only match is alerted as a likely match
(ISSUES / "204.md").write_text("# Old 204\n\nBody.\n")
hi = add("hi-likely", followups.Match(204, "likely", score=0.8), recommended="now", severity="high")
res = signoff.apply(ctx, {hi: "now"})
alerts = [e for e in flow.events() if e.get("kind") == record.FOLLOWUP_ALERT and e.get("finding") == "hi-likely"]
h.test_result("r0-5: a high review item settled with a title match raises an alert with how likely",
              res[0].ok and [a.get("how") for a in alerts] == ["likely"], repr((res, alerts)))

# A listed record keeps its own finding's key, so the same title in another file is not an exact match
TITLE_A = "Missing error handling"
fa = followups.Finding("r0-1", finding_key("src/a.py", TITLE_A), TITLE_A, "Body", "", "finding r0-1",
                       lambda: followups.NO_MATCH)
rec_a: dict = {}
signoff.add(ctx, rec_a, fa, lambda: None, source="review")
h.test_result("r0-41: a listed record stores its finding's key", rec_a.get("key") == fa.key, repr(rec_a))
signoff.close_as(flow, fa.key, 50, {"filed": {"r0-1": rec_a}})
cur = {"filed": {"r0-1": rec_a}}
other = rr.search(ctx, {"id": "r0-9", "file": "src/b.py", "title": TITLE_A, "detail": "d"}, [], cur,
                  found=[], issues=[], fid="r0-9")
same = rr.search(ctx, {"id": "r0-9", "file": "src/a.py", "title": TITLE_A, "detail": "d"}, [], cur,
                 found=[], issues=[], fid="r0-9")
h.test_result("r0-41: the same title in another file is not an exact match of a settled item",
              other.how != "exact" and other.issue != 50, repr(other))
h.test_result("r0-41: the same finding (same file and title) is still found as exact",
              (same.issue, same.how) == (50, "exact"), repr(same))

# r1-2: an item that failed to queue earlier, then settled by a card whose queueing worked, is not "not queued"
stale = add("stale-qe")
signoff._put(flow, dict(item(stale), status="failed", issue=88, queue_error="registry busy"))
pending_rec = add_rec("stale-qe")
filed_rec = {"issue": 88, "matched": True, "queue": {"timing": "now", "state": "queued", "requires": [], "message": ""}}
records = {"filed": {"stale-qe": pending_rec}}
signoff.close_as(flow, "key-stale-qe", 88, records, filed_rec)
row = item(stale)
text = signoff.status_text(row)
h.test_result("r1-2: a settled item drops the stale queue_error of an earlier failed try",
              row["status"] == "done" and "queue_error" not in row and row.get("queue") == filed_rec["queue"]
              and "not queued" not in text, repr((row, text)))
h.test_result("r1-2: the pending record gets the new queue and no queue_error",
              "queue_error" not in pending_rec and pending_rec.get("queue") == filed_rec["queue"],
              repr(pending_rec))

h.summarize_and_exit()
