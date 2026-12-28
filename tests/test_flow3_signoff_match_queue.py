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
from scripts.flow3 import context, followups, repoconfig, signoff, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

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


def add(fid, match=followups.NO_MATCH, **kw):
    """List one finding, as the stages do; the listed item's id."""
    rec = {}
    signoff.add(ctx, rec, followups.Finding(fid, "key-" + fid, "Title " + fid, "Body " + fid, "", "finding " + fid,
                                            lambda: match), lambda: None, source="review", **kw)
    return rec["pending"]


def item(iid):
    return next(i for i in signoff.items(flow) if i["id"] == iid)


def queued():
    return {r["issue"] for r in tickets.load(REPO)}


def listed(fid, number, how, duplicates=""):
    """An item listed for "now" that matched the open issue `number`."""
    (ISSUES / ("%d.md" % number)).write_text("# Old %d\n\nBody.\n" % number)
    return add(fid, followups.Match(number, how, duplicates=duplicates), recommended="now")


# T5: control, what the list showed is queued
CASES = (("likely", 201, 301, ""), ("dup", 202, 302, "r0-1"))
for how, number, _, duplicates in CASES:
    iid = listed("a-" + how, number, how, duplicates)
    res = signoff.apply(ctx, {iid: "now"})
    h.test_result("T5: a listed %s match answered now is queued" % how,
                  res[0].ok and number in queued() and item(iid)["status"] == "done", repr((res, queued())))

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

h.summarize_and_exit()
