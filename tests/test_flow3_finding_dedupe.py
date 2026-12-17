#!/usr/bin/env python3
"""
Table tests for scripts/flow3/finding_dedupe.py (#1053): findings in one review round that name the same file and
the same defect collapse to one, which records the merged ids and the worst severity.
"""
import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.finding_dedupe import (LINE_WINDOW, against_prior, also_text, collapse, groups, into,  # noqa: E402
                                         normalize, same_defect)

h = Harness("flow3 finding dedupe")

Doc = Dict[str, Any]


def f(fid: str, title: str, file: str = "src/a.py", severity: str = "medium", lens: str = "Uncle Bob",
      fix: str = "", status: Optional[str] = None, **extra: Any) -> Doc:
    out: Doc = {"id": fid, "lens": lens, "file": file, "severity": severity, "title": title, "detail": "d"}
    if fix:
        out["suggestion"] = fix
    if status:
        out["status"] = status
    out.update(extra)
    return out


# --- normalize ----------------------------------------------------------------------------------------
for raw, want in [("  Unchecked  None, return!  ", "unchecked none return"), ("load()", "load"), ("", ""),
                  ("A\tB\nC", "a b c")]:
    h.test_result("normalize %r" % raw, normalize(raw) == want, repr(normalize(raw)))

# --- same_defect --------------------------------------------------------------------------------------
LONG_FIX = "Check the return value of load before using it"
cases = [
    ("near-identical titles, one file", f("a", "Unchecked None return from load()"),
     f("b", "unchecked none return from load"), True),
    ("same defect on two files", f("a", "Unchecked None return"), f("b", "Unchecked None return", file="src/b.py"), False),
    ("paths compare normalized", f("a", "Unchecked None return", file="./src/a.py"),
     f("b", "Unchecked None return", file="src//a.py"), True),
    ("empty file never merges", f("a", "Same title", file=""), f("b", "Same title", file=""), False),
    ("titles differing in one short token stay apart", f("a", "thing 1"), f("b", "thing 2"), False),
    ("different titles, same long fix text", f("a", "Loader may return None", fix=LONG_FIX),
     f("b", "Missing guard on result", fix=LONG_FIX + "."), True),
    ("different titles, same terse fix text", f("a", "Loader may return None", fix="Add a test"),
     f("b", "Missing guard on result", fix="add a test"), False),
    ("different titles, different fixes", f("a", "Loader may return None", fix=LONG_FIX),
     f("b", "Helper name is misleading", fix="Rename the helper to say what it loads"), False),
    ("critical, near-identical title, same fix: stays two", f("a", "SQL built from user input!", "src/a.py", "critical",
                                                               fix=LONG_FIX),
     f("b", "SQL built from user input here", fix=LONG_FIX), False),
    ("critical, exact title and fix: merges", f("a", "SQL built from user input", severity="critical", fix=LONG_FIX),
     f("b", "sql built from user input.", severity="high", fix=LONG_FIX), True),
    ("critical, exact title, different fix: stays two", f("a", "SQL built from user input", severity="critical",
                                                           fix=LONG_FIX),
     f("b", "SQL built from user input", fix="Use a parameterised query for the lookup"), False),
    ("security lens, near-identical title: stays two", f("a", "Token logged in plain text", lens="Security Sage"),
     f("b", "Token logged in plain text!!", fix="x"), False),
    ("security lens, exact title and no fix: merges", f("a", "Token logged in plain text", lens="Security Sage"),
     f("b", "token logged in plain text"), True),
    ("security category field is strict", f("a", "Token logged in plain text", category="Security"),
     f("b", "Token logged in plain text now"), False),
    ("security flag is strict", f("a", "Token logged in plain text", security=True),
     f("b", "Token logged in plain text now"), False),
    ("same title, lines 10 and 200: two sites", f("a", "Same title", line=10), f("b", "Same title", line=200), False),
    ("same title, lines 10 and 14: one defect", f("a", "Same title", line=10), f("b", "Same title", line="14"), True),
    ("lines exactly LINE_WINDOW apart still merge", f("a", "Same title", line=10),
     f("b", "Same title", line=10 + LINE_WINDOW), True),
    ("one finding with a line, one without", f("a", "Same title", line=12), f("b", "Same title"), False),
    ("a non-numeric line counts as no line", f("a", "Same title", line="n/a"), f("b", "Same title"), True),
    ("same long fix, lines 5 and 150", f("a", "Loader may return None", fix=LONG_FIX, line=5),
     f("b", "Missing guard on result", fix=LONG_FIX, line=150), False),
    ("a negation word keeps titles apart", f("a", "Lock is released before write"),
     f("b", "Lock is not released before write"), False),
    ("a contracted negation keeps titles apart", f("a", "Caller can retry the write safely"),
     f("b", "Caller can't retry the write safely"), False),
    ("critical, same title/detail/fix, lines 10 and 300", f("a", "SQL built from user input", severity="critical",
                                                             fix=LONG_FIX, line=10),
     f("b", "SQL built from user input", severity="critical", fix=LONG_FIX, line=300), False),
    ("critical, same title/detail/fix and equal lines", f("a", "SQL built from user input", severity="critical",
                                                           fix=LONG_FIX, line=10),
     f("b", "SQL built from user input", severity="critical", fix=LONG_FIX, line=10), True),
    ("critical, lines 10 and 12 (inside the window): still two", f("a", "SQL built from user input",
                                                                    severity="critical", line=10),
     f("b", "SQL built from user input", severity="critical", line=12), False),
    ("critical, different detail: stays two", f("a", "SQL built from user input", severity="critical"),
     f("b", "SQL built from user input", severity="critical", detail="another query"), False),
]
for name, a, b, want in cases:
    h.test_result("same_defect: " + name, same_defect(a, b) is want and same_defect(b, a) is want,
                  "got %r / %r" % (same_defect(a, b), same_defect(b, a)))

# --- groups -------------------------------------------------------------------------------------------
three = [f("r1-1", "Unchecked None return from load()", lens="Uncle Bob", severity="low"),
         f("r1-2", "Helper name is misleading"),
         f("r1-3", "Unchecked None return from load", lens="Rachel", severity="high"),
         f("r1-4", "unchecked none return from load().", lens="Tara TypeSafe", severity="medium")]
group_cases: List[Any] = [
    ("three lenses on one file collapse into the first", three, [["r1-1", "r1-3", "r1-4"], ["r1-2"]]),
    ("refuted findings are never grouped",
     [f("r1-1", "Same title"), f("r1-2", "Same title", status="refuted"), f("r1-3", "Same title", status="refuted")],
     [["r1-1"], ["r1-2"], ["r1-3"]]),
    ("a refuted first finding does not take the others",
     [f("r1-1", "Same title", status="refuted"), f("r1-2", "Same title"), f("r1-3", "Same title")],
     [["r1-1"], ["r1-2", "r1-3"]]),
    ("empty list", [], []),
]
for name, fs, want in group_cases:
    h.test_result("groups: " + name, groups(fs) == want, repr(groups(fs)))

# --- collapse -----------------------------------------------------------------------------------------
kept, rec = collapse(three)
h.test_result("collapse: keeper first, original order, merged ids and the worst severity",
              [k["id"] for k in kept] == ["r1-1", "r1-2"] and kept[0]["merged"] == ["r1-3", "r1-4"]
              and kept[0]["severity"] == "high" and "merged" not in kept[1], repr(kept))
h.test_result("collapse: record counts raw and distinct and maps keeper to merged ids",
              rec == {"raw": 4, "distinct": 2, "merged": {"r1-1": ["r1-3", "r1-4"]}}, repr(rec))
h.test_result("collapse: the input is not changed", "merged" not in three[0] and three[0]["severity"] == "low")
again, rec2 = collapse(kept)
h.test_result("collapse: idempotent on its own output", again == kept
              and rec2 == {"raw": 2, "distinct": 2, "merged": {}}, repr(again))
crit_kept, _ = collapse([f("a", "SQL built from user input", severity="critical"), f("b", "SQL built from user input!"),
                         f("c", "SQL built from user input here")])
h.test_result("collapse: a critical exact duplicate merges, a near one stays",
              [(k["id"], k.get("merged")) for k in crit_kept] == [("a", ["b"]), ("c", None)], repr(crit_kept))
ch_kept, _ = collapse([f("a", "Same title"), f("b", "Same title", challenge="Contrarian Carl disputes this: no")])
h.test_result("collapse: a challenge on a merged copy is not moved to the keeper",
              ch_kept[0]["merged"] == ["b"] and "challenge" not in ch_kept[0], repr(ch_kept))
ln_kept, _ = collapse([f("a", "Same title", line=10), f("b", "Same title", line=14, detail="second site"),
                       f("c", "Same title", line=200)])
h.test_result("collapse: lines 10 and 14 merge, merged_from keeps the copy's line and detail; line 200 stays",
              [k["id"] for k in ln_kept] == ["a", "c"] and ln_kept[0]["line"] == 10 and ln_kept[0]["detail"] == "d"
              and ln_kept[0]["merged_from"] == [{"id": "b", "line": 14, "detail": "second site"}], repr(ln_kept))
h.test_result("also_text: names a merged copy's line when it differs from the keeper's",
              also_text(ln_kept[0]) == " (also b at line 14)", also_text(ln_kept[0]))
ref_in = [f("a", "Same title", status="refuted"), f("b", "Same title")]
h.test_result("collapse: refuted findings pass through untouched", collapse(ref_in)[0] == ref_in)

# --- into: once per round -----------------------------------------------------------------------------
cur: Doc = {"findings": list(three)}
first = [x["id"] for x in into(cur)]
cur["findings"].append(f("r1-9", "Unchecked None return from load"))  # a resumed round with the record kept
h.test_result("into: collapses once and records dedupe; a second call changes nothing",
              first == ["r1-1", "r1-2"] and cur["dedupe"]["raw"] == 4
              and [x["id"] for x in into(cur)] == ["r1-1", "r1-2", "r1-9"], repr(cur))

# --- against_prior: a later round's repeat links to the earlier finding (#1118) ------------------------
r0: Doc = {"findings": [f("r0-1", "Unchecked None return from load()"), f("r0-2", "Helper name misleads"),
                        f("r0-3", "SQL built from user input", severity="critical", fix=LONG_FIX)]}
r1: Doc = {"findings": [f("r1-1", "unchecked none return from load"), f("r1-2", "Totally new problem"),
                        f("r1-3", "SQL built from user input here", severity="critical", fix=LONG_FIX),
                        f("r1-4", "Helper name misleads", repeat_of="r0-9", source="not_landed")]}
linked = against_prior(r1, [r0])
got = {x["id"]: x.get("repeat_of") for x in r1["findings"]}
h.test_result("against_prior: a repeat records repeat_of; a new, a near-critical and a not-landed one are untouched",
              linked == {"r1-1": "r0-1"} and got == {"r1-1": "r0-1", "r1-2": None, "r1-3": None, "r1-4": "r0-9"}, repr(got))
r1["findings"].append(f("r1-9", "Helper name misleads"))
h.test_result("against_prior: once per round; a resumed round changes nothing",
              against_prior(r1, [r0]) == {"r1-1": "r0-1"} and "repeat_of" not in r1["findings"][-1], repr(r1))
r2: Doc = {"findings": [f("r2-1", "Unchecked None return from load")]}
against_prior(r2, [r0, {"findings": [f("r1-1", "Unchecked None return from load", status="refuted"),
                                     f("r1-5", "Unchecked None return from load()")]}])
h.test_result("against_prior: the newest earlier round wins and a refuted one is skipped",
              r2["findings"][0].get("repeat_of") == "r1-5", repr(r2))

# --- also_text ----------------------------------------------------------------------------------------
h.test_result("also_text", also_text({"merged": ["r1-7", "r1-9"]}) == " (also r1-7, r1-9)" and also_text({}) == "")
h.test_result("also_text: a line equal to the keeper's is not repeated",
              also_text({"line": 7, "merged": ["r1-7", "r1-9"], "merged_from": [{"id": "r1-7", "line": 7},
                                                                                 {"id": "r1-9", "line": 9}]})
              == " (also r1-7, r1-9 at line 9)")

# #1117 F32: a not-landed finding absorbed into a model finding still names the original it carries.
nl_kept, _ = collapse([f("r1-1", "Loop leaks a handle"),
                       dict(f("r1-2", "Loop leaks a handle"), source="not_landed", repeat_of="r0-1")])
h.test_result("F32: the keeper of an absorbed not-landed finding takes its source and repeat_of",
              [(k["id"], k.get("source"), k.get("repeat_of")) for k in nl_kept] == [("r1-1", "not_landed", "r0-1")],
              str(nl_kept))
own_kept, _ = collapse([dict(f("r1-1", "Loop leaks a handle"), repeat_of="r0-7"),
                        dict(f("r1-2", "Loop leaks a handle"), source="not_landed", repeat_of="r0-1")])
h.test_result("F32: a keeper with its own repeat_of keeps it",
              own_kept[0].get("repeat_of") == "r0-7" and own_kept[0].get("source") is None, str(own_kept))

h.summarize_and_exit()
