#!/usr/bin/env python3
"""
Spec-blind tests for merging duplicate review findings before verification (#1053): the text rule, the
protection of critical and security findings, collapse, Carl's proposed groups and the group verdict.
Pure functions only: no model, no repo.

Test names carry the behaviour number as "T<n>".
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import copy
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.steps import review_dedupe as dd  # noqa: E402

h = Harness("Flow v3 duplicate review findings")

SAGE = "Security Sage"
T8_A = "T8 points to a check.py that is not in the change"
T8_B = "T8 references a check.py that is not part of this change"
CACHE = "the cache is never cleared on logout"


def finding(fid: str, title: str, *, file: str = "src/a.py", line: int = 3, severity: str = "medium",
            lens: str = "Uncle Bob", detail: Optional[str] = None, suggestion: Optional[str] = None,
            **extra: Any) -> Dict[str, Any]:
    f: Dict[str, Any] = {"id": fid, "lens": lens, "file": file, "line": line, "severity": severity,
                         "title": title, "detail": detail if detail is not None else "detail from " + fid}
    if suggestion is not None:
        f["suggestion"] = suggestion
    f.update(extra)
    return f


def check(name: str, fn: Callable[[], Any]) -> None:
    """`fn` returns (passed, message); an exception is a red test, not a crash of the suite."""
    try:
        passed, message = fn()
    except Exception as exc:  # noqa: BLE001 - reported as a failing test, then the suite goes on
        passed, message = False, "%s: %s" % (type(exc).__name__, exc)
    h.test_result(name, passed, message)


def equals(name: str, got: Callable[[], Any], want: Any) -> None:
    def run() -> Any:
        value = got()
        return type(value) is type(want) and value == want, "got %r, want %r" % (value, want)
    check(name, run)


def shape(out: List[Dict[str, Any]]) -> List[Any]:
    """(id, merged ids, merged_by) per finding, in output order."""
    return [(f["id"], list(f.get("merged") or []), f.get("merged_by")) for f in out]


# ---- T1: same_defect ------------------------------------------------------------------------------

def pair(a: Dict[str, Any], b: Dict[str, Any]) -> Any:
    return a, b


def titled(a: str, b: str, **kw_b: Any) -> Any:
    return pair(finding("r1-1", a), finding("r1-2", b, **kw_b))


LONG_FIX = "Return early when the input list is empty"
PREFIX = ("The helper reads the whole file into memory before checking its size which can exhaust memory "
          "on very large inputs given by users of the tool")[:120]
SCOUT_NOTE = "%s (A scout's note; the diff was small, so this lens got no full reviewer.)"


def scout(fid: str, tail: str) -> Dict[str, Any]:
    return finding(fid, PREFIX, source="scout", detail=SCOUT_NOTE % (PREFIX + tail))


T1 = [
    ("reordered title words", True,
     titled("the parser drops the last row", "the last row the parser drops")),
    ("./src/a.py against src/a.py", True,
     pair(finding("r1-1", CACHE, file="./src/a.py"), finding("r1-2", CACHE, file="src/a.py"))),
    ("different titles, equal long suggestion", True,
     pair(finding("r1-1", "empty input crashes the sorter", suggestion=LONG_FIX),
          finding("r1-2", "no guard for a blank batch", suggestion=LONG_FIX))),
    ("lines 3 apart", True, titled(CACHE, CACHE, line=6)),
    ("same title on two files", False, titled(CACHE, CACHE, file="src/b.py")),
    ("empty file on both", False,
     pair(finding("r1-1", CACHE, file=""), finding("r1-2", CACHE, file=""))),
    ("does check against does not check", False,
     titled("the loader does check the checksum", "the loader does not check the checksum")),
    ("exit code 1 against exit code 2", False,
     titled("the wrapper returns exit code 1 on failure", "the wrapper returns exit code 2 on failure")),
    ("test for foo_a against test for foo_b", False,
     titled("there is no test for foo_a", "there is no test for foo_b")),
    ("equal short suggestion", False,
     pair(finding("r1-1", "empty input crashes the sorter", suggestion="Add a test"),
          finding("r1-2", "the retry loop never backs off", suggestion="Add a test"))),
    ("lines 40 apart", False, titled(CACHE, CACHE, line=43)),
    ("scout findings, same cut title, different detail", False,
     pair(scout("r1-1", " in the read path"), scout("r1-2", " in the upload handler"))),
    ("lines 10 apart (the window edge)", True, titled(CACHE, CACHE, line=13)),
    ("lines 11 apart (one past the window)", False, titled(CACHE, CACHE, line=14)),
    ("five distinct suggestion words (below MIN_FIX_WORDS)", False,
     pair(finding("r1-1", "empty input crashes the sorter", suggestion="one two three four five"),
          finding("r1-2", "the retry loop never backs off", suggestion="one two three four five"))),
    ("six distinct suggestion words (at MIN_FIX_WORDS)", True,
     pair(finding("r1-1", "empty input crashes the sorter", suggestion="one two three four five six"),
          finding("r1-2", "the retry loop never backs off", suggestion="one two three four five six"))),
    ("two scouts, different titles, same detail", True,
     pair(finding("r1-1", "the parser drops the last row", source="scout", detail=SCOUT_NOTE % (PREFIX + " in the read path")),
          finding("r1-2", "rows vanish from the parser", source="scout", detail=SCOUT_NOTE % (PREFIX + " in the read path")))),
    ("scout against a full reviewer, same detail", True,
     pair(scout("r1-1", " in the read path"),
          finding("r1-2", "rows vanish from the parser", detail=SCOUT_NOTE % (PREFIX + " in the read path")))),
    ("scout against a full reviewer, different detail", False,
     pair(scout("r1-1", " in the read path"),
          finding("r1-2", "rows vanish from the parser", detail="something else entirely"))),
]
h.test_result("T1: the scout title is 120 characters", len(PREFIX) == 120, str(len(PREFIX)))
for name, want, (a, b) in T1:
    equals("T1: %s is %s" % (name, want), lambda: dd.same_defect(a, b), want)

# ---- T2: protection of critical and security findings ----------------------------------------------

LEAK = "the token is logged in plain text"


def twin(fid: str, title: str, **kw: Any) -> Dict[str, Any]:
    """Same detail and suggestion for every twin, so only what a row changes differs."""
    return finding(fid, title, detail="the token reaches the log", suggestion="mask it", **kw)


T2_APART = [
    ("two criticals, punctuation differs",
     twin("r1-1", LEAK, severity="critical"), twin("r1-2", "The token is logged in plain-text!", severity="critical")),
    ("two criticals, wording differs",
     twin("r1-1", LEAK, severity="critical"), twin("r1-2", "in plain text the token is logged", severity="critical")),
    ("critical against a medium near-duplicate",
     twin("r1-1", LEAK, severity="critical"), twin("r1-2", "The token is logged in plain text.")),
    ("two security-lens near-duplicates",
     twin("r1-1", LEAK, lens=SAGE), twin("r1-2", "The token is logged in plain text.", lens=SAGE)),
]
for name, a, b in T2_APART:
    equals("T2: same_defect is False for %s" % name, lambda: dd.same_defect(a, b), False)
    equals("T2: collapse keeps %s apart" % name, lambda: shape(dd.collapse([a, b])),
           [("r1-1", [], None), ("r1-2", [], None)])

crit_a = twin("r1-1", LEAK, severity="critical")
crit_b = twin("r1-2", LEAK, severity="critical", lens="Code Rot Cody")
equals("T2: an exact critical duplicate is the same defect", lambda: dd.same_defect(crit_a, crit_b), True)
equals("T2: an exact critical duplicate is merged", lambda: shape(dd.collapse([crit_a, crit_b])),
       [("r1-1", ["r1-2"], "rule")])

# ---- T3: collapse -------------------------------------------------------------------------------------

THREE = [
    finding("r1-1", "the parser drops the last row", severity="high", lens="Uncle Bob", detail="seen on read"),
    finding("r1-2", "The parser drops the last row.", severity="medium", lens="Code Rot Cody",
            detail="the final record is lost", challenge="first doubt"),
    finding("r1-3", "the parser drops the last row", file="src/b.py", lens="Uncle Bob", detail="same in b"),
    finding("r1-4", "the last row the parser drops", severity="low", lens="Consistency Checker",
            detail="off by one at the end", challenge="second doubt"),
]


def t3() -> None:
    given = copy.deepcopy(THREE)
    out = dd.collapse(given)
    first = out[0]
    h.test_result("T3: collapse leaves the input unchanged", given == THREE, str(given))
    h.test_result("T3: exactly two findings", len(out) == 2, str(shape(out)))
    h.test_result("T3: the first keeps the earliest id and lists the others in input order",
                  shape(out) == [("r1-1", ["r1-2", "r1-4"], "rule"), ("r1-3", [], None)], str(shape(out)))
    h.test_result("T3: severity is the group maximum", first.get("severity") == "high", str(first.get("severity")))
    h.test_result("T3: merged_lenses names the absorbed lenses",
                  {"Code Rot Cody", "Consistency Checker"} <= set(first.get("merged_lenses") or []),
                  str(first.get("merged_lenses")))
    copies = {c.get("id"): c for c in first.get("merged_from") or []}
    h.test_result("T3: merged_from holds each absorbed copy",
                  sorted(copies) == ["r1-2", "r1-4"]
                  and all(copies[f["id"]].get(k) == f[k] for f in (THREE[1], THREE[3])
                          for k in ("lens", "severity", "title", "file", "line", "detail")),
                  str(first.get("merged_from")))
    challenge = str(first.get("challenge"))
    h.test_result("T3: the challenges are joined", "first doubt" in challenge and "second doubt" in challenge, challenge)
    detail = str(first.get("detail"))
    h.test_result("T3: the absorbed details are appended",
                  all(t in detail for t in ("seen on read", "the final record is lost", "off by one at the end")),
                  detail)
    every = [i for f in out for i in [f["id"]] + list(f.get("merged") or [])]
    h.test_result("T3: every input id appears exactly once", sorted(every) == ["r1-1", "r1-2", "r1-3", "r1-4"],
                  str(every))


def guarded(name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        h.test_result("%s raised no exception" % name, False, "%s: %s" % (type(exc).__name__, exc))


guarded("T3", t3)

# ---- T4: no transitive groups, survivor choice, reviewer keys ------------------------------------------

CHAIN = [finding("r1-1", CACHE, line=1), finding("r1-2", CACHE, line=9), finding("r1-3", CACHE, line=17)]
equals("T4: A matches B, B matches C, A does not match C",
       lambda: [dd.same_defect(CHAIN[0], CHAIN[1]), dd.same_defect(CHAIN[1], CHAIN[2]),
                dd.same_defect(CHAIN[0], CHAIN[2])], [True, True, False])


def t4_chain() -> Any:
    out = dd.collapse(CHAIN)
    groups = [{f["id"], *(f.get("merged") or [])} for f in out]
    return not any({"r1-1", "r1-3"} <= g for g in groups), str(shape(out))


check("T4: A and C are never in one group", t4_chain)

PLAIN_HIGH = finding("r1-1", LEAK, severity="high", detail="the token reaches the log")
SAGE_MEDIUM = finding("r1-2", LEAK, lens=SAGE, detail="the token reaches the log")
equals("T4: pick_survivor prefers the security member (second)",
       lambda: dd.pick_survivor([PLAIN_HIGH, SAGE_MEDIUM]), 1)
equals("T4: pick_survivor prefers the security member (first)",
       lambda: dd.pick_survivor([SAGE_MEDIUM, PLAIN_HIGH]), 0)
equals("T4: the security survivor keeps its id and lens and takes the highest severity",
       lambda: [(f["id"], f["lens"], f["severity"], f.get("merged"))
                for f in dd.collapse([PLAIN_HIGH, SAGE_MEDIUM])],
       [("r1-2", SAGE, "high", ["r1-1"])])

FORGED: Dict[str, Any] = {"merged": ["r9-9"], "merged_from": [{"id": "r9-9"}], "merged_by": "carl"}
equals("T4: merge keys a reviewer wrote are stripped",
       lambda: [k for k in FORGED if k in dd.collapse([finding("r1-1", CACHE, **copy.deepcopy(FORGED))])[0]], [])

LOW_HIGH = [finding("r1-1", CACHE, severity="medium"), finding("r1-2", CACHE, severity="high")]
equals("T4: pick_survivor takes the later high member over the earlier medium",
       lambda: dd.pick_survivor(LOW_HIGH), 1)
equals("T4: a non-security group keeps the highest-severity later member",
       lambda: [(f["id"], f["severity"], f.get("merged")) for f in dd.collapse(LOW_HIGH)],
       [("r1-2", "high", ["r1-1"])])


def t4_fill_suggestion() -> Any:
    out = dd.collapse([finding("r1-1", CACHE, line=None), finding("r1-2", CACHE, line=None, suggestion="Mask it")])
    dd.finish_merged(out[0])
    return out[0].get("suggestion") == "Mask it", str(out[0].get("suggestion"))


check("T4: a merged finding with no suggestion takes one from an absorbed copy", t4_fill_suggestion)


def t4_fill_line() -> Any:
    f: Dict[str, Any] = {"id": "r1-1", "title": CACHE, "severity": "medium", "merged": ["r1-2"],
                         "merged_from": [{"id": "r1-2", "title": CACHE, "severity": "medium", "line": 7}]}
    dd.finish_merged(f)
    return f.get("line") == 7, repr(f.get("line"))


check("T4: a merged finding with no line takes one from an absorbed copy", t4_fill_line)

# ---- T5: Carl's groups ----------------------------------------------------------------------------------

POOL = [
    finding("r1-1", T8_A, line=3),
    finding("r1-2", T8_B, line=4),
    finding("r1-3", T8_B, file="src/b.py"),
    finding("r1-4", T8_B, line=90),
    finding("r1-5", T8_B, severity="critical"),
    finding("r1-6", "T8 names a missing check.py", line=5),
]
T5_CHECK = [
    ("a valid group", True, [["r1-1", "r1-2"]]),
    ("an unknown id", False, [["r1-1", "r9-9"]]),
    ("an id in two groups", False, [["r1-1", "r1-2"], ["r1-2", "r1-6"]]),
    ("a one-id group", False, [["r1-1"]]),
    ("members on different files", False, [["r1-1", "r1-3"]]),
    ("members with distant lines", False, [["r1-1", "r1-4"]]),
    ("a critical member that is not an exact duplicate", False, [["r1-1", "r1-5"]]),
]
for name, want, groups in T5_CHECK:
    equals("T5: check_groups is %s for %s" % (want, name), lambda: dd.check_groups(groups, POOL), want)

SHOWN = ["r1-1", "r1-2"]
GOOD_ITEM = {"ids": ["r1-1", "r1-2"]}
equals("T5: parse_groups reads a well-formed list", lambda: dd.parse_groups([GOOD_ITEM], SHOWN),
       [["r1-1", "r1-2"]])
T5_PARSE = [
    ("None", None),
    ("a string", "r1-1, r1-2"),
    ("a dict", GOOD_ITEM),
    ("a non-list", 7),
    ("an item without ids", [GOOD_ITEM, {"why": "same"}]),
    ("non-string ids", [{"ids": [1, 2]}]),
    ("an id not shown", [{"ids": ["r1-1", "r9-9"]}]),
]
for name, raw in T5_PARSE:
    equals("T5: parse_groups returns [] for %s" % name, lambda: dd.parse_groups(raw, SHOWN), [])

REWORDED = [finding("r1-1", T8_A), finding("r1-2", T8_B)]
equals("T5: the text rule alone leaves the reworded pair apart", lambda: shape(dd.collapse(REWORDED)),
       [("r1-1", [], None), ("r1-2", [], None)])
equals("T5: a valid Carl group is merged and marked carl",
       lambda: shape(dd.collapse(REWORDED, [["r1-1", "r1-2"]])), [("r1-1", ["r1-2"], "carl")])

ONE_BAD = REWORDED + [finding("r1-3", CACHE, line=3), finding("r1-4", CACHE, line=3)]
equals("T5: one bad group drops every Carl group and keeps the text-rule merges",
       lambda: shape(dd.collapse(ONE_BAD, [["r1-1", "r1-2"], ["r1-3", "r9-9"]])),
       [("r1-1", [], None), ("r1-2", [], None), ("r1-3", ["r1-4"], "rule")])

RULE_FIRST = [finding("r1-1", T8_A, detail="d"), finding("r1-2", T8_A, detail="d"), finding("r1-3", T8_B)]
equals("T5: Carl's group joins the whole text-rule group",
       lambda: shape(dd.collapse(RULE_FIRST, [["r1-2", "r1-3"]])), [("r1-1", ["r1-2", "r1-3"], "carl")])
equals("T5: a Carl group inside one text-rule group stays marked rule",
       lambda: shape(dd.collapse(RULE_FIRST[:2], [["r1-1", "r1-2"]])), [("r1-1", ["r1-2"], "rule")])

OTHER_WORDS = "logout leaves stale entries behind in memory"
for name, severity, other_file in (("a critical member with a non-exact copy", "critical", "src/a.py"),
                                   ("members on different files", "medium", "src/b.py")):
    found = [
        finding("r1-1", CACHE, severity=severity, detail="d"),
        finding("r1-2", CACHE, severity=severity, detail="d"),
        finding("r1-3", OTHER_WORDS, file=other_file),
        finding("r1-4", T8_A, line=60),
        finding("r1-5", T8_B, line=61),
    ]
    equals("T5: no Carl join is applied with %s" % name,
           lambda: shape(dd.collapse(found, [["r1-2", "r1-3"], ["r1-4", "r1-5"]])),
           [("r1-1", ["r1-2"], "rule"), ("r1-3", [], None), ("r1-4", [], None), ("r1-5", [], None)])

# ---- T6: group_verdict -------------------------------------------------------------------------------------

COMMAND = "grep -n check src/a.py"


def ruling(fid: str, verdict: str, command: str = "") -> Dict[str, Any]:
    return {"finding_id": fid, "verdict": verdict, "evidence": "evidence for " + fid, "command": command}


def ruled(*rows: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {r["finding_id"]: r for r in rows}


MERGED = finding("r1-1", CACHE, merged=["r1-2"])
T6 = [
    ("kept refuted, absorbed confirmed", ruled(ruling("r1-1", "refuted"), ruling("r1-2", "confirmed")),
     "confirmed", {"r1-1": "refuted", "r1-2": "confirmed"}),
    ("every id refuted", ruled(ruling("r1-1", "refuted"), ruling("r1-2", "refuted")),
     "refuted", {"r1-1": "refuted", "r1-2": "refuted"}),
    ("absorbed unruled, kept refuted", ruled(ruling("r1-1", "refuted")),
     "refuted", {"r1-1": "refuted", "r1-2": "unruled"}),
    ("refuted plus needs_measurement",
     ruled(ruling("r1-1", "refuted"), ruling("r1-2", "needs_measurement", COMMAND)),
     "needs_measurement", {"r1-1": "refuted", "r1-2": "needs_measurement"}),
]
for name, rulings, verdict, members in T6:
    def t6_row() -> Any:
        got = dd.group_verdict(MERGED, rulings) or {}
        ok = got.get("verdict") == verdict and got.get("member_verdicts") == members
        if verdict == "needs_measurement":
            ok = ok and got.get("command") == COMMAND
        return ok, repr(got)

    check("T6: %s gives %s with every member's verdict" % (name, verdict), t6_row)


def t6_single() -> Any:
    own = ruling("r1-1", "refuted")
    got = dd.group_verdict(finding("r1-1", CACHE), ruled(own)) or {}
    return all(got.get(k) == own[k] for k in ("verdict", "evidence")), repr(got)


check("T6: a finding with no merged ids returns its own ruling", t6_single)

# ---- T7: finish_merged (stage 2, after verification) ------------------------------------------------------

def absorbed(fid: str, title: str, *, lens: str = "Code Rot Cody", severity: str = "high",
             line: Optional[int] = 9, detail: str = "copy detail", suggestion: Optional[str] = "copy fix") -> Dict[str, Any]:
    return finding(fid, title, lens=lens, severity=severity, line=line, detail=detail, suggestion=suggestion)


def kept_finding(verdicts: Dict[str, str], copies: List[Dict[str, Any]], severity: str = "low") -> Dict[str, Any]:
    """A kept finding (r1-1, lens Uncle Bob, line 3, detail 'kept detail') that absorbed `copies`, before stage 2."""
    f = finding("r1-1", "kept title", lens="Uncle Bob", severity=severity, line=3, detail="kept detail",
                suggestion="kept fix")
    f["merged"] = [c["id"] for c in copies]
    f["merged_from"] = copies
    f["merged_by"] = "rule"
    f["merged_lenses"] = []
    f["member_verdicts"] = verdicts
    return f


def done(verdicts: Dict[str, str], copies: List[Dict[str, Any]], severity: str = "low") -> Dict[str, Any]:
    f = kept_finding(verdicts, copies, severity)
    dd.finish_merged(f)
    return f


equals("T7: kept refuted, absorbed confirmed: title, lens, line, suggestion, detail and severity come from the copy",
       lambda: (lambda f: (f["title"], f["lens"], f["line"], f["suggestion"], f["detail"], f["severity"]))(
           done({"r1-1": "refuted", "r1-2": "confirmed"}, [absorbed("r1-2", "copy title")])),
       ("copy title", "Code Rot Cody", 9, "copy fix", "copy detail", "high"))
equals("T7: kept refuted, absorbed confirmed: the kept lens moves to merged_lenses",
       lambda: done({"r1-1": "refuted", "r1-2": "confirmed"}, [absorbed("r1-2", "copy title")])["merged_lenses"],
       ["Uncle Bob"])
equals("T7: kept unruled, absorbed confirmed: the copy's title is used",
       lambda: done({"r1-1": "unruled", "r1-2": "confirmed"}, [absorbed("r1-2", "copy title")])["title"],
       "copy title")
equals("T7: pick order takes confirmed over an earlier needs_measurement",
       lambda: done({"r1-1": "refuted", "r1-2": "needs_measurement", "r1-3": "confirmed"},
                    [absorbed("r1-2", "measure copy"), absorbed("r1-3", "confirmed copy")])["title"],
       "confirmed copy")
equals("T7: pick order takes needs_measurement over an earlier live copy with no verdict",
       lambda: done({"r1-1": "refuted", "r1-3": "needs_measurement"},
                    [absorbed("r1-2", "any copy"), absorbed("r1-3", "measure copy")])["title"],
       "measure copy")
equals("T7: pick order falls back to the first live copy when none is confirmed or needs measurement",
       lambda: done({"r1-1": "refuted"}, [absorbed("r1-2", "any copy"), absorbed("r1-3", "second copy")])["title"],
       "any copy")
equals("T7: a security-lens absorbed copy gives the finding its lens",
       lambda: done({"r1-1": "refuted", "r1-2": "confirmed"}, [absorbed("r1-2", "sec copy", lens=SAGE)])["lens"],
       SAGE)


def t7_cleared() -> Any:
    f = done({"r1-1": "refuted", "r1-2": "confirmed"}, [absorbed("r1-2", "copy title", line=None, suggestion=None)])
    return ("line" not in f and "suggestion" not in f), repr({k: f.get(k) for k in ("line", "suggestion")})


check("T7: line and suggestion are cleared when the absorbed copy has none", t7_cleared)

equals("T7: severity ignores refuted members (kept high and critical refuted; live low wins)",
       lambda: done({"r1-1": "refuted", "r1-2": "confirmed", "r1-3": "refuted"},
                    [absorbed("r1-2", "copy title", severity="low"),
                     absorbed("r1-3", "refuted copy", severity="critical")], severity="high")["severity"],
       "low")
equals("T7: severity ignores a refuted absorbed copy when the kept finding stands",
       lambda: done({"r1-1": "confirmed", "r1-2": "refuted"},
                    [absorbed("r1-2", "refuted copy", severity="critical")], severity="medium")["severity"],
       "medium")


def t7_detail_clean() -> Any:
    f = done({"r1-1": "refuted", "r1-2": "confirmed", "r1-3": "refuted"},
             [absorbed("r1-2", "copy title", detail="copy detail"),
              absorbed("r1-3", "refuted copy", detail="refuted detail")])
    detail = str(f.get("detail"))
    ok = (detail == "copy detail" and "kept detail" not in detail and "refuted detail" not in detail
          and "r1-3" not in detail and "also reported as" not in detail.lower())
    return ok, repr(detail)


check("T7: the detail holds no text from the refuted kept finding or the refuted copy", t7_detail_clean)

equals("T7: a live copy that is not the picked one is listed as also reported, a refuted one is not",
       lambda: done({"r1-1": "refuted", "r1-2": "confirmed", "r1-3": "needs_measurement", "r1-4": "refuted"},
                    [absorbed("r1-2", "copy title", detail="copy detail"),
                     absorbed("r1-3", "measure copy", detail="measure detail"),
                     absorbed("r1-4", "refuted copy", detail="refuted detail")])["detail"],
       "copy detail\nAlso reported as r1-3 (Code Rot Cody): measure copy. measure detail Fix: copy fix")
equals("T7: every member refuted: the kept title stays and the live fallback lists the copy as also reported",
       lambda: (lambda f: (f["title"], f["lens"], f["detail"]))(
           done({"r1-1": "refuted", "r1-2": "refuted"}, [absorbed("r1-2", "copy title", detail="copy detail")])),
       ("kept title", "Uncle Bob",
        "kept detail\nAlso reported as r1-2 (Code Rot Cody): copy title. copy detail Fix: copy fix"))

h.summarize_and_exit()
