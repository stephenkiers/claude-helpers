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

from scripts.flow3.finding_dedupe import also_text, collapse, groups, into, normalize, same_defect  # noqa: E402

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
h.test_result("collapse: a challenge on a merged finding moves to a keeper with none",
              ch_kept[0].get("challenge") == "Contrarian Carl disputes this: no", repr(ch_kept))
ref_in = [f("a", "Same title", status="refuted"), f("b", "Same title")]
h.test_result("collapse: refuted findings pass through untouched", collapse(ref_in)[0] == ref_in)

# --- into: once per round -----------------------------------------------------------------------------
cur: Doc = {"findings": list(three)}
first = [x["id"] for x in into(cur)]
cur["findings"].append(f("r1-9", "Unchecked None return from load"))  # a resumed round with the record kept
h.test_result("into: collapses once and records dedupe; a second call changes nothing",
              first == ["r1-1", "r1-2"] and cur["dedupe"]["raw"] == 4
              and [x["id"] for x in into(cur)] == ["r1-1", "r1-2", "r1-9"], repr(cur))

# --- also_text ----------------------------------------------------------------------------------------
h.test_result("also_text", also_text({"merged": ["r1-7", "r1-9"]}) == " (also r1-7, r1-9)" and also_text({}) == "")

h.summarize_and_exit()
