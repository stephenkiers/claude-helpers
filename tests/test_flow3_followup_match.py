#!/usr/bin/env python3
"""
Table tests for scripts/flow3/followup_match.py (#981, #780): the follow-up finding key, the marker (render and
parse) and the exact match.
"""
import sys
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.followup_match import (  # noqa: E402
    Candidate, Marker, exact_match, finding_key, normal_file, normal_title, parse_marker, render_marker,
    same_file_candidates, LIKELY_THRESHOLD, likely_match, likely_score,
)

h = Harness("flow3 follow-up match")

# --- normalising ---------------------------------------------------------------------------------------------

TITLES: List[Tuple[str, str]] = [
    ("Fix  the Bug!", "fix the bug"),
    ("  --leading and trailing--  ", "leading and trailing"),
    ("snake_case_name", "snake case name"),
    ("Café -- naïve", "café naïve"),
    ("!!!", ""),
    ("", ""),
]
for raw, want in TITLES:
    got = normal_title(raw)
    h.test_result("normal_title(%r)" % raw, got == want, "got %r want %r" % (got, want))

FILES: List[Tuple[str, str]] = [
    ("./scripts/a.py", "scripts/a.py"),
    ("  scripts/a.py  ", "scripts/a.py"),
    (" ./scripts/a.py", "scripts/a.py"),
    ("././a.py", "a.py"),
    ("scripts/./a.py", "scripts/./a.py"),
    ("", ""),
]
for raw, want in FILES:
    got = normal_file(raw)
    h.test_result("normal_file(%r)" % raw, got == want, "got %r want %r" % (got, want))

# --- finding key ---------------------------------------------------------------------------------------------

K = finding_key("scripts/a.py", "Fix the bug")
h.test_result("key is 12 lower hex characters", len(K) == 12 and all(c in "0123456789abcdef" for c in K), K)
h.test_result("key is stable", finding_key("scripts/a.py", "Fix the bug") == K)

SAME_KEY: List[Tuple[str, str, str]] = [
    ("case differs", "scripts/a.py", "FIX THE BUG"),
    ("punctuation differs", "scripts/a.py", "Fix: the bug."),
    ("spacing differs", "scripts/a.py", "  Fix   the\tbug "),
    ("leading ./ on the file", "./scripts/a.py", "Fix the bug"),
]
for name, f, t in SAME_KEY:
    h.test_result("same key when " + name, finding_key(f, t) == K)

DIFF_KEY: List[Tuple[str, str, str]] = [
    ("file differs", "scripts/b.py", "Fix the bug"),
    ("title differs", "scripts/a.py", "Fix the other bug"),
    ("no file", "", "Fix the bug"),
]
for name, f, t in DIFF_KEY:
    h.test_result("different key when " + name, finding_key(f, t) not in ("", K))

for t in ("", "   ", "?!", "--"):
    h.test_result("empty normalised title %r has no key" % t, finding_key("scripts/a.py", t) == "")

# --- render and parse ----------------------------------------------------------------------------------------

MARKERS: List[Tuple[str, Marker]] = [
    ("plain", Marker(K, "981-some-slug", 123, "medium", ("scripts/a.py", "tests/test_a.py"))),
    ("no pr, no files", Marker(K, "981-some-slug", None, "low", ())),
    ("comment closer in a file name", Marker(K, "f", 1, "high", ("a-->b.py", "c--d.py", "e->f"))),
    ("comment closer in the flow name", Marker(K, "981--x-->y", 2, "low", ())),
    ("comment closer in the severity", Marker(K, "f", 3, "--> <!--", ("a",))),
    ("quotes and backslashes", Marker(K, 'f"q\\', 4, "lo'w", ('a"b.py', "c\\d.py"))),
    ("newline in a file name", Marker(K, "f", 5, "low", ("a\nb.py", "c\r\nd"))),
    ("non-ASCII", Marker(K, "981-café", 6, "élevé", ("docs/naïve.md", "日本.py"))),
    ("a fake marker inside a file name", Marker(K, "f", 7, "low", ('<!-- flow3-followup {"key":"zzz"} -->',))),
    ("empty key", Marker("", "f", None, "", ())),
]
for name, m in MARKERS:
    text = render_marker(m)
    lines = text.split("\n")
    h.test_result("render gives two lines: " + name, len(lines) == 2, repr(text))
    h.test_result("machine line is one comment: " + name,
                  lines[-1].startswith("<!-- flow3-followup {") and lines[-1].endswith("} -->")
                  and lines[-1].count("-->") == 1 and "--" not in lines[-1][4:-3],
                  lines[-1])
    got = parse_marker("Some issue text.\n\n" + text)
    h.test_result("round-trips: " + name, got == m, "got %r want %r" % (got, m))

VIS = render_marker(Marker(K, "981-some-slug", 123, "medium", ("a.py", "b.py"))).split("\n")[0]
h.test_result("visible line with a PR",
              VIS == "Raised by flow 981-some-slug for PR #123; severity medium; files: a.py, b.py.", VIS)
VIS = render_marker(Marker(K, "981-some-slug", None, "low", ())).split("\n")[0]
h.test_result("visible line with no PR and no files",
              VIS == "Raised by flow 981-some-slug; severity low; files: none named.", VIS)

M1 = Marker("aaaaaaaaaaaa", "f1", 1, "low", ("a.py",))
M2 = Marker("bbbbbbbbbbbb", "f2", 2, "high", ("b.py",))
PARSE: List[Tuple[str, object, Optional[Marker]]] = [
    ("no marker", "Just an issue body.", None),
    ("empty body", "", None),
    ("None body", None, None),
    ("not a string", 12345, None),
    ("broken JSON", "<!-- flow3-followup {not json} -->", None),
    ("JSON array", "<!-- flow3-followup [1,2] -->", None),
    ("JSON with no key", '<!-- flow3-followup {"flow":"f"} -->', None),
    ("JSON with a non-string key", '<!-- flow3-followup {"key":5} -->', None),
    ("other comment tag", '<!-- flow3-other {"key":"k"} -->', None),
    ("unclosed comment", '<!-- flow3-followup {"key":"k"}', None),
    ("only a key", '<!-- flow3-followup {"key":"k"} -->', Marker("k", "", None, "", ())),
    ("wrong-typed optional fields",
     '<!-- flow3-followup {"key":"k","flow":7,"pr":"12","severity":null,"files":"a.py"} -->',
     Marker("k", "", None, "", ())),
    ("boolean pr", '<!-- flow3-followup {"key":"k","pr":true} -->', Marker("k", "", None, "", ())),
    ("non-string file entries dropped", '<!-- flow3-followup {"key":"k","files":["a",1,null,"b"]} -->',
     Marker("k", "", None, "", ("a", "b"))),
    ("two markers: last wins", render_marker(M1) + "\n\nmore\n" + render_marker(M2), M2),
    ("marker in the middle", "Intro.\n\n" + render_marker(M1) + "\n\nOutro text.", M1),
    ("broken marker after a good one", render_marker(M1) + "\n<!-- flow3-followup {oops} -->", None),
]
for name, body, want in PARSE:
    try:
        got = parse_marker(body)  # type: ignore[arg-type]
        h.test_result("parse: " + name, got == want, "got %r want %r" % (got, want))
    except Exception as e:  # pragma: no cover - the point is that it never raises
        h.test_result("parse: " + name, False, "raised %r" % e)


# --- exact match ---------------------------------------------------------------------------------------------

def marked(number: int, key: str, files: Tuple[str, ...] = ("scripts/a.py",), title: str = "Whatever") -> Candidate:
    return Candidate(number, title, "Body.\n\n" + render_marker(Marker(key, "f", None, "low", files)))


def plain(number: int, title: str) -> Candidate:
    return Candidate(number, title, "No marker here.")


OTHER = "cccccccccccc"
MATCH: List[Tuple[str, str, str, List[Candidate], Optional[int]]] = [
    ("no candidates", "scripts/a.py", "Fix the bug", [], None),
    ("marker key match", "scripts/a.py", "Fix the bug", [marked(10, K)], 10),
    ("marker key match with a reworded title", "./scripts/a.py", "fix: THE bug", [marked(10, K, title="Else")], 10),
    ("title-only match", "scripts/a.py", "Fix the bug", [plain(11, "fix the BUG!")], 11),
    ("marker match beats a lower title-only match", "scripts/a.py", "Fix the bug",
     [plain(5, "Fix the bug"), marked(20, K)], 20),
    ("lowest marker match wins", "scripts/a.py", "Fix the bug", [marked(30, K), marked(12, K), marked(40, K)], 12),
    ("lowest title-only match wins", "scripts/a.py", "Fix the bug",
     [plain(30, "Fix the bug"), plain(7, "fix the bug"), plain(9, "Fix the bug.")], 7),
    ("a different key with the same title does not match by title", "scripts/a.py", "Fix the bug",
     [marked(3, OTHER, title="Fix the bug")], None),
    ("a different file is a different key", "scripts/b.py", "Fix the bug", [marked(3, K)], None),
    ("empty title never matches", "scripts/a.py", "!!", [plain(1, "!!"), plain(2, ""), marked(3, "")], None),
    ("unrelated titles do not match", "scripts/a.py", "Fix the bug", [plain(1, "Fix the other bug")], None),
    ("a broken marker counts as unmarked", "scripts/a.py", "Fix the bug",
     [Candidate(4, "Fix the bug", "<!-- flow3-followup {oops} -->")], 4),
]
for name, f, t, cands, want in MATCH:
    got = exact_match(f, t, cands)
    h.test_result("exact_match: " + name, got == want, "got %r want %r" % (got, want))

h.test_result("exact_match takes any iterable", exact_match("scripts/a.py", "Fix the bug", iter([marked(8, K)])) == 8)

# --- same-file candidates ------------------------------------------------------------------------------------

CA = marked(30, "k1", ("scripts/a.py",))
CB = marked(10, "k2", ("./scripts/b.py", "scripts/c.py"))
CN = marked(20, "k3", ())
CP = plain(5, "scripts/a.py")
SAME: List[Tuple[str, List[str], List[Candidate], List[int]]] = [
    ("no files", [], [CA, CB], []),
    ("only blank files", ["", "  "], [CA, CB], []),
    ("no marked candidates", ["scripts/a.py"], [CP], []),
    ("one file", ["scripts/a.py"], [CA, CB, CN, CP], [30]),
    ("normalised on both sides", ["scripts/b.py"], [CA, CB], [10]),
    ("several files, ordered by number", [" ./scripts/a.py", "scripts/c.py"], [CA, CB, CN], [10, 30]),
    ("no overlap", ["scripts/z.py"], [CA, CB, CN], []),
]
for name, files, cands, want_nums in SAME:
    got_nums = [c.number for c in same_file_candidates(files, cands)]
    h.test_result("same_file_candidates: " + name, got_nums == want_nums, "got %r want %r" % (got_nums, want_nums))

# --- likely match: any open issue, by title words (#1118) -----------------------------------------------------

LIKELY: List[Tuple[str, str, str, List[Candidate], Optional[int]]] = [
    ("an exact reword matches", "src/a.py", "Cache key ignores the locale",
     [plain(9, "cache key ignores locale!")], 9),
    ("an unrelated title does not match", "src/a.py", "Cache key ignores the locale",
     [plain(9, "Retry loop never backs off")], None),
    ("the basename bonus tips a borderline case", "scripts/flow3/inbox.py",
     "status table drops alert rows sorting order", [plain(3, "inbox status table drops alert")], 3),
    ("the same borderline case without the basename does not match", "src/a.py",
     "status table drops alert rows sorting order", [plain(3, "inbox status table drops alert")], None),
    ("an empty title never matches", "src/a.py", "a to", [plain(2, "a to")], None),
    ("a tie goes to the lowest number", "src/a.py", "Cache key ignores the locale",
     [plain(12, "cache key ignores locale"), plain(7, "Cache key ignores the locale")], 7),
]
for name, f, t, cands, want in LIKELY:
    got = likely_match(f, t, cands)
    h.test_result("likely_match: " + name, got == want, "got %r want %r" % (got, want))
h.test_result("likely_score records the rounded score",
              likely_score("src/a.py", "Cache key ignores the locale", plain(9, "cache key ignores locale")) == 1.0
              and LIKELY_THRESHOLD == 0.6)

h.summarize_and_exit()
