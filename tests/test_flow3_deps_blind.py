#!/usr/bin/env python3
"""Tests for scripts/flow3/deps.py: the one dependency reader, the met table and the doctor lines."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import deps  # noqa: E402

h = Harness("flow3 deps")


def prov(result) -> dict:
    return {e["issue"]: e["provenance"] for e in result["edges"]}


# --- T1: read_edges provenance -------------------------------------------------------------------
body = "Requires: #2\n- Blocked by #3\nDepends on #4\n```\nRequires: #5\n```\n- [ ] #6\n"
r = deps.read_edges(1, stored=[10, 11, 12], stored_source={"10": "body", "11": "split", "12": "bogus"},
                    body=body, links=[7, 1], sub_issues=[8])
h.test_result("T1 stored provenance, unknown -> tower",
              prov(r).get(10) == "body" and prov(r).get(11) == "split" and prov(r).get(12) == "tower"
              and deps.provenance_of("bogus") == "tower" and deps.provenance_of(None) == "tower", str(r))
h.test_result("T1 body lines, fenced ignored, links, self-edge dropped",
              prov(r).get(2) == "body" and prov(r).get(3) == "body" and prov(r).get(4) == "body"
              and 5 not in prov(r) and prov(r).get(7) == "github-link" and 1 not in prov(r), str(r))
h.test_result("T1 sub-issues/task-list only for epics", 8 not in prov(r) and 6 not in prov(r), str(r))
re_ = deps.read_edges(1, body=body, sub_issues=[8], epic=True)
h.test_result("T1 epic reads sub-issues and task-list",
              prov(re_).get(8) == "sub-issue" and prov(re_).get(6) == "task-list", str(re_))
r2 = deps.read_edges(1, stored=[10, 11, 12], stored_source={"10": "body", "11": "split", "12": "bogus"}, body=body, links=[7, 1], sub_issues=[8])
h.test_result("T1 deterministic order", r == r2 and [e["issue"] for e in r["edges"]] == [e["issue"] for e in r2["edges"]])

# --- T2: conflicts -------------------------------------------------------------------------------
c = deps.read_edges(1, body="Requires: #2\n", stored=[], stored_source={})
h.test_result("T2 body-only gives source-only and is in edges",
              [(x["issue"], x["kind"]) for x in c["conflicts"]] == [(2, "source-only")] and prov(c).get(2) == "body", str(c))
c = deps.read_edges(1, body="nothing here", stored=[3], stored_source={"3": "body"})
h.test_result("T2 stored body edge missing from body gives stored-only",
              [(x["issue"], x["kind"]) for x in c["conflicts"]] == [(3, "stored-only")], str(c))
c = deps.read_edges(1, body="nothing here", stored=[3], stored_source={"3": "tower"}, links=[])
h.test_result("T2 tower edge never stored-only", c["conflicts"] == [], str(c))
c = deps.read_edges(1, stored=[3, 4], stored_source={"3": "body", "4": "github-link"}, body=None, links=None)
h.test_result("T2 unread sources give no conflicts", c["conflicts"] == [], str(c))

# --- T3: met table -------------------------------------------------------------------------------
DONE = {"issue": 5, "status": "done"}
STOP = {"issue": 5, "status": "stopped"}
DONE_ROW = {"issue": 5, "state": "done", "source": "backfill", "merged": ""}
CASES = [
    ("flow done beats override", dict(flows=[DONE], overrides=[5], states={5: "open"}), "merged"),
    ("done row", dict(rows=[DONE_ROW], overrides=[5]), "merged"),
    ("override beats merged", dict(overrides=[5], merged=[5]), "override"),
    ("merged beats closed", dict(merged=[5], states={5: "closed"}), "merged"),
    ("closed strict unverified", dict(states={5: "closed"}, unverified={5: "boom"}), "unverified"),
    ("closed strict unmerged", dict(states={5: "closed"}), "closed-unmerged"),
    ("closed strict unmerged, stopped flow", dict(states={5: "closed"}, flows=[STOP]), "closed-unmerged"),
    ("closed not strict", dict(states={5: "closed"}, unverified={5: "boom"}, strict=False), "closed"),
    ("unverified over stopped", dict(states={5: "open"}, unverified={5: "boom"}, flows=[STOP]), "unverified"),
    ("stopped over open", dict(states={5: "open"}, flows=[STOP]), "stopped"),
    ("open", dict(states={5: "open"}), "open"),
    ("unknown", dict(), "unknown"),
]
for name, kw, want in CASES:
    v = deps.met(5, deps.evidence(**kw))
    h.test_result("T3 " + name, v["why"] == want and v["met"] == (want in ("merged", "override", "closed")),
                  "%s: %s" % (want, v))
h.test_result("T3 verdicts keep order",
              [v["issue"] for v in deps.verdicts([7, 5], deps.evidence(merged=[5]))] == [7, 5])

# --- T4: messages --------------------------------------------------------------------------------
for why in ("closed-unmerged", "unverified", "stopped", "open", "unknown"):
    h.test_result("T4 message for " + why, bool(deps.message_for(5, why, "boom").strip()))
m = deps.message_for(5, "closed-unmerged")
h.test_result("T4 closed-unmerged names the ways out",
              "reopen" in m and "link the merged PR" in m and "`deps.strict_closed: false`" in m, m)
m = deps.message_for(5, "unverified", "boom")
h.test_result("T4 unverified has reason and fetch", "boom" in m and "fetch" in m, m)

# --- T5: cycles and dangling ---------------------------------------------------------------------
h.test_result("T5 self-loop", deps.find_cycle({1: [1]}, 1) in ([1, 1], [1]), str(deps.find_cycle({1: [1]}, 1)))
p2 = deps.find_cycle({1: [2], 2: [1]}, 1)
p3 = deps.find_cycle({1: [2], 2: [3], 3: [1]}, 1)
h.test_result("T5 two-node cycle path", p2 is not None and {1, 2} <= set(p2), str(p2))
h.test_result("T5 three-node cycle path", p3 is not None and {1, 2, 3} <= set(p3), str(p3))
h.test_result("T5 DAG has no cycle", deps.find_cycle({1: [2, 3], 2: [3], 3: []}, 1) is None)
h.test_result("T5 dangling in order",
              deps.dangling([9, 2, 8, 3], known=[2], readable=[3]) == [9, 8])

# --- T6: doctor lines ----------------------------------------------------------------------------
def lines(rows, ev=None, conflicts=None, readable=()):
    return deps.doctor_lines(rows=rows, ev=ev or deps.evidence(), conflicts=conflicts or {},
                             readable=readable, readable_known=True)


def row(issue, requires=(), **kw):
    return {"issue": issue, "state": "queued", "requires": list(requires), **kw}


out = lines([row(1, [99])])
h.test_result("T6 dangling WARN", any(x.startswith("WARN deps") and "99" in x for x in out), str(out))
out = lines([row(1, [2]), row(2, [1])], deps.evidence(states={1: "open", 2: "open"}))
h.test_result("T6 cycle WARN", any(x.startswith("WARN deps") and "cycle" in x.lower() for x in out), str(out))
out = lines([row(1, [7])], deps.evidence(states={7: "closed"}))
h.test_result("T6 closed-unmerged WARN", any(x.startswith("WARN deps") and "7" in x for x in out), str(out))
out = lines([row(1)], conflicts={1: [{"issue": 2, "kind": "source-only", "sources": ["body"]}]}, readable=[2])
h.test_result("T6 conflict WARN", any(x.startswith("WARN deps") and "2" in x for x in out), str(out))
done = {"issue": 8, "state": "done", "source": "backfill", "merged": "", "requires": []}
out = lines([done, row(9, [8])], deps.evidence(rows=[done]))
h.test_result("T6 backfill-met is a note, not WARN",
              any(x.startswith("note deps") and "8" in x for x in out) and not any(x.startswith("WARN") for x in out), str(out))
out = lines([row(1, [99], state="removed")])
h.test_result("T6 removed rows ignored", out == [], str(out))

h.summarize_and_exit()
