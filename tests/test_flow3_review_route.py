#!/usr/bin/env python3
"""
Table tests for scripts/flow3/steps/review_route.py (#981): the pure routing of triage items between doing_it and
deferred, which deferred items are filed without a card, and the exact match against what this flow already filed
and the open follow-up issues. The end-to-end path through the review stage is in tests/test_flow3_review.py.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import copy
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import finding_route  # noqa: E402
from scripts.flow3.followup_match import Candidate, Marker, finding_key, render_marker  # noqa: E402
from scripts.flow3.steps import review_route as rr  # noqa: E402
from scripts.flow3.provider import OpenItem  # noqa: E402

h = Harness("Flow v3 review routing")

CHANGED = ["src/a.py"]


def fnd(fid: str, severity: str = "medium", file: str = "src/a.py", title: str = "A thing") -> Dict[str, Any]:
    return {"id": fid, "severity": severity, "file": file, "title": title, "detail": "d", "suggestion": "fix " + fid,
            "lens": "Uncle Bob"}


def tri(doing: Sequence[Dict[str, Any]] = (), deferred: Sequence[Dict[str, Any]] = ()) -> Dict[str, Any]:
    return {"doing_it": [dict(i) for i in doing], "needs_you": [], "needs_measurement": [],
            "deferred": [dict(i) for i in deferred]}


def ids(t: Dict[str, Any], bucket: str) -> List[str]:
    return [str(i["finding_id"]) for i in t[bucket]]


# ---- signals ----------------------------------------------------------------------------------
h.test_result("signals: no scope gives None (the item is left as before)",
              rr.signals({"finding_id": "x"}, fnd("x"), CHANGED) is None)
h.test_result("signals: an unknown scope gives None", rr.signals({"scope": "maybe"}, fnd("x"), CHANGED) is None)
s = rr.signals({"scope": "own_change", "widens": True}, fnd("x", "high"), CHANGED)
h.test_result("signals: own_change, widens, severity and inside files",
              s is not None and s.own_change and not s.required and s.widens and s.severity == "high"
              and not s.outside_files, repr(s))
s = rr.signals({"scope": "required", "files": ["src/b.py"]}, fnd("x"), CHANGED)
h.test_result("signals: required, the item's own files decide outside, widens only when exactly true",
              s is not None and s.required and s.outside_files and not s.widens, repr(s))
s = rr.signals({"scope": "beyond", "widens": "yes"}, fnd("x", ""), CHANGED)
h.test_result("signals: an empty severity is None, a non-bool widens is false",
              s is not None and s.severity is None and not s.widens and not s.own_change, repr(s))

# ---- route_triage: one row per case ---------------------------------------------------------------
# (name, doing items, deferred items, findings, expected doing ids, expected deferred ids)
F_MED_IN = fnd("m-in")
F_MED_OUT = fnd("m-out", file="src/b.py")
F_LOW_IN = fnd("l-in", "low")
F_LOW_OUT = fnd("l-out", "low", file="src/b.py")
F_HIGH = fnd("h", "high", file="src/b.py")
Row = Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], List[str], List[str]]
ROWS: List[Row] = [
    ("doing_it without scope stays", [{"finding_id": "m-out", "fix": "f"}], [], [F_MED_OUT], ["m-out"], []),
    ("doing_it own_change stays", [{"finding_id": "m-out", "fix": "f", "scope": "own_change"}], [], [F_MED_OUT],
     ["m-out"], []),
    ("doing_it required stays", [{"finding_id": "m-out", "fix": "f", "scope": "required"}], [], [F_MED_OUT],
     ["m-out"], []),
    ("doing_it high beyond moves to deferred (#1118: severity never fixes beyond the ticket)",
     [{"finding_id": "h", "fix": "f", "scope": "beyond"}], [], [F_HIGH], [], ["h"]),
    ("doing_it medium beyond moves to deferred", [{"finding_id": "m-in", "fix": "f", "scope": "beyond"}], [],
     [F_MED_IN], [], ["m-in"]),
    ("doing_it low beyond outside stays where the triage put it",
     [{"finding_id": "l-out", "fix": "f", "scope": "beyond"}], [], [F_LOW_OUT], ["l-out"], []),
    ("deferred without scope stays", [], [{"finding_id": "l-in", "reason": "r"}], [F_LOW_IN], [], ["l-in"]),
    ("deferred low inside, not widening, moves to doing_it (related low)", [],
     [{"finding_id": "l-in", "reason": "r", "scope": "beyond"}], [F_LOW_IN], ["l-in"], []),
    ("deferred low inside but widening stays", [],
     [{"finding_id": "l-in", "reason": "r", "scope": "beyond", "widens": True}], [F_LOW_IN], [], ["l-in"]),
    ("deferred low outside stays", [], [{"finding_id": "l-out", "reason": "r", "scope": "beyond"}], [F_LOW_OUT],
     [], ["l-out"]),
    ("deferred medium beyond stays (to be filed)", [], [{"finding_id": "m-in", "reason": "r", "scope": "beyond"}],
     [F_MED_IN], [], ["m-in"]),
    ("deferred own_change moves to doing_it", [], [{"finding_id": "m-out", "reason": "r", "scope": "own_change"}],
     [F_MED_OUT], ["m-out"], []),
    ("deferred plan non-goal is never routed", [],
     [{"finding_id": "m-out", "reason": "r", "scope": "own_change", "kind": "non_goal", "non_goal": "N1"}],
     [F_MED_OUT], [], ["m-out"]),
]
for name, doing, deferred, findings, want_doing, want_def in ROWS:
    t = tri(doing, deferred)
    rr.route_triage(t, {f["id"]: f for f in findings}, CHANGED)
    h.test_result("route_triage: " + name, ids(t, "doing_it") == want_doing and ids(t, "deferred") == want_def,
                  str(t))

t = tri(deferred=[{"finding_id": "l-in", "reason": "r", "scope": "beyond"}])
rr.route_triage(t, {"l-in": F_LOW_IN}, CHANGED)
item = t["doing_it"][0]
h.test_result("route_triage: a related low gets the fix text, its file and the related-low reason",
              item["fix"] == "fix l-in" and item["files"] == ["src/a.py"] and item["route"]["action"] == "fix"
              and "low-severity fix inside files this PR already changes" in item["route"]["reason"], str(item))

t = tri(doing=[{"finding_id": "m-in", "fix": "f", "scope": "beyond", "issue_title": "T", "files": ["src/a.py"]}])
rr.route_triage(t, {"m-in": F_MED_IN}, CHANGED)
item = t["deferred"][0]
h.test_result("route_triage: a medium moved to deferred is a beyond_ticket item carrying its title and files",
              item["kind"] == "beyond_ticket" and item["issue_title"] == "T" and item["files"] == ["src/a.py"]
              and item["route"]["action"] == "file" and item["reason"] == item["route"]["reason"], str(item))

t0 = tri(doing=[{"finding_id": "m-in", "fix": "f"}], deferred=[{"finding_id": "m-out", "reason": "r"}])
t = copy.deepcopy(t0)
rr.route_triage(t, {"m-in": F_MED_IN, "m-out": F_MED_OUT}, CHANGED)
h.test_result("route_triage: items without scope are left byte-for-byte as they were", t == t0, str(t))

# A tracked name with ' (' is a changed file: it is routed inside the change and stored exactly as written.
PAREN = "docs/plan (draft).md"
CHANGED_PAREN = CHANGED + [PAREN]
F_PAREN = fnd("p-in", file=PAREN)
t = tri(deferred=[{"finding_id": "p-in", "reason": "r", "scope": "own_change"}])
rr.route_triage(t, {"p-in": F_PAREN}, CHANGED_PAREN)
h.test_result("route_triage: a finding on a changed file named 'docs/plan (draft).md' is inside the change and its "
              "stored files keep the name unchanged",
              ids(t, "doing_it") == ["p-in"] and t["deferred"] == [] and t["doing_it"][0]["files"] == [PAREN]
              and t["doing_it"][0]["route"]["action"] == "fix", str(t))
h.test_result("named_files: a changed or own file with ' (' is kept whole for routing",
              rr.named_files({"files": [PAREN]}, fnd("x"), CHANGED_PAREN) == [PAREN]
              and rr.named_files({}, F_PAREN, CHANGED_PAREN) == [PAREN])
h.test_result("raw_files: entries are stored as written, never split (a comma name or a note-only entry)",
              rr.raw_files({"files": ["src/x,y.py", "(see notes)"]}, fnd("x")) == ["src/x,y.py", "(see notes)"]
              and rr.raw_files({"files": []}, F_PAREN) == [PAREN])
h.test_result("named_files: an entry that splits to nothing is kept as written",
              rr.named_files({"files": ["(see notes)"]}, fnd("x")) == ["(see notes)"])

# A combined finding file is split for routing when the triage item names no files, and when it copies the string.
COMBINED = "src/a.py, src/b.py"
BOTH = ["src/a.py", "src/b.py"]
F_COMBINED = fnd("c-in", file=COMBINED)
h.test_result("named_files: a finding's combined file with no triage files is split into its paths",
              rr.named_files({}, F_COMBINED, BOTH) == BOTH, repr(rr.named_files({}, F_COMBINED, BOTH)))
h.test_result("named_files: a triage entry copying a combined file string is split into its paths",
              rr.named_files({"files": [COMBINED]}, F_COMBINED, BOTH) == BOTH,
              repr(rr.named_files({"files": [COMBINED]}, F_COMBINED, BOTH)))
s = rr.signals({"scope": "own_change"}, F_COMBINED, BOTH)
h.test_result("signals: a combined finding file whose paths are all changed is not outside the change",
              s is not None and s.outside_files is False, repr(s))
s = rr.signals({"scope": "own_change", "files": [COMBINED]}, F_COMBINED, BOTH)
h.test_result("signals: a triage entry copying a combined file whose paths are all changed is not outside the change",
              s is not None and s.outside_files is False, repr(s))

# ---- auto_file_items --------------------------------------------------------------------------
t = tri(deferred=[{"finding_id": "m-in", "reason": "r", "scope": "beyond"},
                  {"finding_id": "l-out", "reason": "r", "scope": "beyond"},
                  {"finding_id": "m-out", "reason": "r"},
                  {"finding_id": "h", "reason": "r", "scope": "beyond", "kind": "non_goal", "non_goal": "N1"}])
by = {f["id"]: f for f in (F_MED_IN, F_LOW_OUT, F_MED_OUT, F_HIGH)}
rr.route_triage(t, by, CHANGED)
h.test_result("auto_file_items: a medium, a low, the unscoped and the non-goal are none of them (#1118)",
              rr.auto_file_items(t, by) == [], str(t))
t = tri(deferred=[{"finding_id": "h", "reason": "r", "scope": "beyond"},
                  {"finding_id": "m-in", "reason": "r", "scope": "beyond"}])
by = {f["id"]: f for f in (F_HIGH, F_MED_IN)}
rr.route_triage(t, by, CHANGED)
h.test_result("auto_file_items: a high beyond the ticket is filed; the medium goes to the tracker instead (#1118)",
              [i["finding_id"] for i in rr.auto_file_items(t, by)] == ["h"]
              and [i["finding_id"] for i in rr.unrelated_low_items(t, by)] == ["m-in"], str(t))
t = tri(deferred=[{"finding_id": "x", "reason": "r", "scope": "beyond"}])
bx = {"x": fnd("x", "")}
rr.route_triage(t, bx, CHANGED)
h.test_result("auto_file_items: an unknown severity is not low, so it is filed",
              [i["finding_id"] for i in rr.auto_file_items(t, bx)] == ["x"], str(t))

# ---- filed_candidates and existing_match --------------------------------------------------------
KEY = finding_key("src/a.py", "A thing")
rounds = [{"filed": {"r0-1": {"issue": 5, "title": "Reworded title", "key": KEY},
                     "r0-2": {"intent": "file", "title": "half", "key": "k"},
                     "r0-3": {"issue": 6, "title": "Human filed"}}}]
cands = rr.filed_candidates(rounds, {"filed": {"r1-1": {"issue": None, "title": "failed", "error": "e"}}})
h.test_result("filed_candidates: only records with an issue number; a keyed one carries a marker, a human one does not",
              [c.number for c in cands] == [5, 6] and "flow3-followup" in cands[0].body and cands[1].body == "",
              str(cands))
f = fnd("r1-1")
h.test_result("existing_match: an earlier round's filing of the same file and title is found by key, however titled",
              rr.existing_match(f, {}, cands, []) == 5)
h.test_result("existing_match: a human-filed issue with the same title is found by title",
              rr.existing_match(fnd("r1-1", title="Human filed"), {}, cands, []) == 6)
opened = [Candidate(9, "Something else", render_marker(Marker(KEY, "other-flow", 3, "medium", ("src/a.py",))))]
h.test_result("existing_match: an open marker issue from another flow is found",
              rr.existing_match(f, {}, [], opened) == 9)
h.test_result("existing_match: another file with the same title is not a match",
              rr.existing_match(fnd("x", file="src/z.py"), {}, cands[:1], opened) is None)

# ---- unrelated_low_items: one row per case ----------------------------------------------------------------
# (name, deferred items, findings, expected ids)
LowRow = Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]], List[str]]
LOW_ROWS: List[LowRow] = [
    ("a low outside the PR's files", [{"finding_id": "l-out", "reason": "r", "scope": "beyond"}], [F_LOW_OUT],
     ["l-out"]),
    ("a low inside but widening", [{"finding_id": "l-in", "reason": "r", "scope": "beyond", "widens": True}],
     [F_LOW_IN], ["l-in"]),
    ("a related low (moved to doing_it) is not one", [{"finding_id": "l-in", "reason": "r", "scope": "beyond"}],
     [F_LOW_IN], []),
    ("a medium is one (#1118)", [{"finding_id": "m-in", "reason": "r", "scope": "beyond"}], [F_MED_IN], ["m-in"]),
    ("a high is not one (it is auto-filed)", [{"finding_id": "h", "reason": "r", "scope": "beyond"}], [F_HIGH], []),
    ("a security-flagged medium is not one (it is auto-filed)",
     [{"finding_id": "s", "reason": "r", "scope": "beyond"}],
     [dict(fnd("s", file="src/z.py"), lens="Security Sage")], []),
    ("an unscoped low is not one (it stays a card)", [{"finding_id": "l-out", "reason": "r"}], [F_LOW_OUT], []),
    ("a low plan non-goal is not one",
     [{"finding_id": "l-out", "reason": "r", "scope": "beyond", "kind": "non_goal", "non_goal": "N1"}], [F_LOW_OUT],
     []),
    ("a nit counts as low", [{"finding_id": "n", "reason": "r", "scope": "beyond"}],
     [fnd("n", "nit", file="src/z.py")], ["n"]),
]
for name, deferred, findings, want in LOW_ROWS:
    t = tri(deferred=deferred)
    by = {f["id"]: f for f in findings}
    rr.route_triage(t, by, CHANGED)
    got_low = [i["finding_id"] for i in rr.unrelated_low_items(t, by)]
    h.test_result("unrelated_low_items: " + name, got_low == want and not (set(got_low) & {
        i["finding_id"] for i in rr.auto_file_items(t, by)}), str(t))

# ---- major and infer_scopes (#1118) ---------------------------------------------------------------
for f, want in ((fnd("x", "critical"), True), (fnd("x", "high"), True), (fnd("x", ""), True),
                (fnd("x", "urgent"), True), (fnd("x", "medium"), False), (fnd("x", "low"), False),
                (fnd("x", "nit"), False), (dict(fnd("x", "low"), lens="Security Sage"), True),
                (dict(fnd("x", "low"), category="security"), True), (dict(fnd("x", "minor"), security=True), True)):
    h.test_result("major(%s, %s): %s" % (f["severity"] or "no severity", f.get("lens"), want), rr.major(f) is want)

t = tri(doing=[{"finding_id": "m-out", "fix": "f"}],
        deferred=[{"finding_id": "l-out", "reason": "r"}, {"finding_id": "l-in", "reason": "r"},
                  {"finding_id": "m-in", "reason": "r", "kind": "non_goal", "non_goal": "N1"},
                  {"finding_id": "nofile", "reason": "r"}, {"finding_id": "h", "reason": "r", "scope": "required"}])
by = {f["id"]: f for f in (F_MED_OUT, F_LOW_OUT, F_LOW_IN, F_MED_IN, fnd("nofile", file=""), F_HIGH)}
rr.infer_scopes(t, by, ["./src/a.py"])
sc = {i["finding_id"]: (i.get("scope"), i.get("scope_inferred")) for b in ("doing_it", "deferred") for i in t[b]}
h.test_result("infer_scopes: outside is beyond, inside is own_change; doing_it, non-goals, file-less and scoped items"
              " are untouched",
              sc == {"m-out": (None, None), "l-out": ("beyond", True), "l-in": ("own_change", True),
                     "m-in": (None, None), "nofile": (None, None), "h": ("required", None)}, str(sc))
rr.route_triage(t, by, CHANGED)
h.test_result("infer_scopes: a scope-less low outside the change then reaches the tracker list, not a card",
              [i["finding_id"] for i in rr.unrelated_low_items(t, by)] == ["l-out"], str(t))

t = tri(deferred=[{"finding_id": "l-out", "reason": "r"}, {"finding_id": "l-in", "reason": "r"}])
rr.infer_scopes(t, by, [], base_known=False)
h.test_result("#1117 F8: with no merge base every scope-less deferral with a file is own_change, never beyond",
              [(i["finding_id"], i.get("scope")) for i in t["deferred"]] == [("l-out", "own_change"),
                                                                             ("l-in", "own_change")], str(t))

t = tri(deferred=[{"finding_id": "l-in", "reason": "r"}])
rr.infer_scopes(t, by, CHANGED)
rr.route_triage(t, by, CHANGED)
h.test_result("#1117: a scope-less deferral naming a PR file is moved to doing it, still marked scope_inferred",
              [(i["finding_id"], i.get("scope"), i.get("scope_inferred")) for i in t["doing_it"]]
              == [("l-in", "own_change", True)] and t["deferred"] == [], str(t))

_rounds = [{"filed": {"a": {"issue": 4}, "b": {"issue": 5, "matched": True}, "c": {"intent": "file"}}}]
h.test_result("#1117: own_filings is the issues this flow filed itself, not ones it matched or only intended",
              rr.own_filings(_rounds, {"filed": {"d": {"issue": 9}, "e": {"issue": 6, "matched": "likely"}}})
              == {4, 9})
_open = [OpenItem(4, "Cache key ignores locale", "issue"), OpenItem(11, "cache key ignores the locale!", "issue")]
_f = {"file": "src/a.py", "title": "Cache key ignores the locale"}
h.test_result("#1117: likely_existing skips this flow's own filings and returns the next best with its score",
              rr.likely_existing(_f, _open, {4}) == (11, 1.0) and rr.likely_existing(_f, _open, {4, 11}) is None,
              str(rr.likely_existing(_f, _open, {4})))

h.test_result("FIX_GUARDS still names the related-low guard", finding_route.RELATED_LOW in finding_route.FIX_GUARDS)

# ---- #780: duplicate references and their replacement ---------------------------------------------
for text, want in (("Duplicate of r0-10", ["r0-10"]),
                   ("File it together with r0-5", ["r0-5"]),
                   ("Same as r1-2", ["r1-2"]),
                   ("See the r0-10 issue", []),
                   ("This is a duplicate of r0-3. See r0-4 for context.", ["r0-3"]),
                   ("DUPLICATE: r0-1 and r0-2; unrelated r0-9", ["r0-1", "r0-2"]),
                   ("same as r0-1, same as r0-1", ["r0-1"]),
                   ("duplicate of pr0-1", []),
                   ("", [])):
    h.test_result("dup_refs(%r)" % text, rr.dup_refs(text) == want, str(rr.dup_refs(text)))

for text, numbers, want in (("See the r0-10 issue", {"r0-10": 745}, "See #745"),
                            ("Duplicate of r0-1", {"r0-1": 12}, "Duplicate of #12"),
                            ("Relates to r0-3", {}, "Relates to r0-3 (not filed)"),
                            ("Relates to r0-3 (not filed)", {}, "Relates to r0-3 (not filed)"),
                            ("r0-1 and r0-2", {"r0-1": 7}, "#7 and r0-2 (not filed)"),
                            ("The r1-1 issue covers it", {"r1-1": 3}, "#3 covers it"),
                            ("no ids here", {"r0-1": 1}, "no ids here")):
    h.test_result("replace_refs(%r)" % text, rr.replace_refs(text, numbers) == want, rr.replace_refs(text, numbers))

rounds = [{"filed": {"r0-1": {"issue": 5, "title": "t"}, "r0-2": {"intent": "file", "title": "t"}}}]
cur = {"filed": {"r1-1": {"issue": 8, "title": "t", "dup_of": ["r1-4"]}}}
h.test_result("filed_numbers: every round's filed or matched issue, not an intent",
              rr.filed_numbers(rounds, cur) == {"r0-1": 5, "r1-1": 8}, str(rr.filed_numbers(rounds, cur)))
for name, fid, refs, want in (("a ref to an earlier round's filing", "r1-2", ["r0-1"], {"issue": 5, "card": "r0-1"}),
                              ("a ref to an unfiled card", "r1-2", ["r0-2"], None),
                              ("no refs", "r1-2", [], None),
                              ("a card that an already-filed card says it duplicates", "r1-4", [],
                               {"issue": 8, "card": "r1-1"})):
    got = rr.dup_match(fid, refs, rounds, cur)
    h.test_result("dup_match: %s" % name, got == want, str(got))

# ---- #1210: the haiku check on a borderline title --------------------------------------------------
from types import SimpleNamespace  # noqa: E402
from scripts.flow3.followup_match import borderline  # noqa: E402

_bf = {"id": "r0-1", "file": "src/cache.py", "title": "Cache key ignores locale setting", "detail": "d"}
_near = [OpenItem(20, "Cache key drops the user setting", "issue"), OpenItem(21, "Unrelated billing page", "issue"),
         OpenItem(22, "Cache key ignores locale setting", "issue")]
h.test_result("#1210: borderline lists only titles between the floor and the threshold, best first",
              [n for n, _ in borderline("src/cache.py", _bf["title"], _near)] == [20], str(borderline("src/cache.py", _bf["title"], _near)))

_calls: List[Any] = []
_answer: Dict[str, Any] = {"issue": 20}


class _Out:
    def __init__(self, output: Any) -> None:
        self.output = output


def _fake_call(ctx: Any, spec: Any) -> Any:
    _calls.append(spec.role)
    if _answer.get("boom"):
        raise OSError("down")
    return _Out(_answer)


_ctx = SimpleNamespace(worktree=Path("."), flow=SimpleNamespace(path=Path("x")))
_orig_call, _orig_journal = rr.questions.model_call, rr.record.journal
rr.questions.model_call, rr.record.journal = _fake_call, lambda *a, **k: None
try:
    got = rr.judge_borderline(_ctx, _bf, _near, set())
    h.test_result("#1210: judge_borderline returns the offered issue the model picks, with its score",
                  got is not None and got[0] == 20 and _calls == ["dup_judge"], str(got))
    _answer.update(issue=99)
    h.test_result("#1210: a number that was not offered is no match", rr.judge_borderline(_ctx, _bf, _near, set()) is None)
    _answer.update(issue=0)
    h.test_result("#1210: the model saying 0 is no match", rr.judge_borderline(_ctx, _bf, _near, set()) is None)
    _answer.update(issue=20, boom=True)
    h.test_result("#1210: a failed call is no match, not a stop", rr.judge_borderline(_ctx, _bf, _near, set()) is None)
    _answer.pop("boom")
    n = len(_calls)
    h.test_result("#1210: no near title means no call; this flow's own filing is skipped",
                  rr.judge_borderline(_ctx, _bf, [], set()) is None
                  and rr.judge_borderline(_ctx, _bf, _near[:1], {20}) is None and len(_calls) == n)
    h.test_result("#1210: an exact title needs no call", rr.likely_or_judged(_ctx, _bf, _near, set()) == (22, 1.0)
                  and len(_calls) == n)
    _answer.update(issue=0)
    _high = [OpenItem(23, "The cache key ignores the locale setting", "issue")]
    h.test_result("#1290: a high-scoring title alone is no match: the judge is asked and its no stands",
                  rr.likely_match("src/cache.py", _bf["title"], _high) is not None
                  and rr.likely_or_judged(_ctx, _bf, _high, set()) is None and len(_calls) == n + 1)
finally:
    rr.questions.model_call, rr.record.journal = _orig_call, _orig_journal

h.summarize_and_exit()
