#!/usr/bin/env python3
"""
Tests for the low-severity tracker issue (#981): the pure text rules in scripts/flow3/low_tracker.py (table-driven),
and scripts/flow3/low_tracker_issue.py against LocalProvider and a failing fake: finding or creating the tracker,
recording its number per repo, no duplicate lines, ticked lines counting as present, the read-back retry, and two
concurrent adds both landing. The end-to-end path through the review stage is in tests/test_flow3_review.py.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-lowtracker-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import low_tracker as lt  # noqa: E402
from scripts.flow3 import low_tracker_issue as lti  # noqa: E402
from scripts.flow3.followup_match import finding_key  # noqa: E402
from scripts.flow3.provider import Issue, LocalProvider, ProviderError  # noqa: E402

h = Harness("Flow v3 low-severity tracker")

K1 = finding_key("src/a.py", "A nit")
K2 = finding_key("src/b.py", "Another nit")
L1 = lt.entry_line(K1, "A nit", "src/a.py", 4, "7-flow-abc", 12)
L2 = lt.entry_line(K2, "Another nit", "src/b.py", None, "7-flow-abc", None)

# ---- entry_line: one row per case ----------------------------------------------------------------
# (name, args, expected line)
ENTRY_ROWS: List[Tuple[str, Tuple[Any, ...], str]] = [
    ("file, line, flow and PR", ("k1", "A nit", "src/a.py", 4, "f", 12),
     "- [ ] A nit (src/a.py:4; flow f, PR #12) <!-- flow3-low k1 -->"),
    ("no line, no PR", ("k1", "A nit", "src/a.py", None, "f", None),
     "- [ ] A nit (src/a.py; flow f) <!-- flow3-low k1 -->"),
    ("no file", ("k1", "A nit", "", None, "f", None), "- [ ] A nit (no file named; flow f) <!-- flow3-low k1 -->"),
    ("newlines collapse to one line", ("k1", "A\nmultiline\n title", "src/\na.py", "4\n", "f\ng", None),
     "- [ ] A multiline title (src/ a.py:4; flow f g) <!-- flow3-low k1 -->"),
    ("a comment opener in the title is escaped", ("k1", "a <!-- b", "f.py", None, "f", None),
     "- [ ] a &lt;!-- b (f.py; flow f) <!-- flow3-low k1 -->"),
    ("`--` and `>` in the key are escaped", ("a-->b", "t", "f.py", None, "f", None),
     "- [ ] t (f.py; flow f) <!-- flow3-low a\\u002d\\u002d\\u003eb -->"),
]
for name, args, want in ENTRY_ROWS:
    got = lt.entry_line(*args)
    h.test_result("entry_line: " + name, got == want and "\n" not in got, got)

# ---- keys_in, is_tracker, fits ---------------------------------------------------------------------------
KEY_ROWS: List[Tuple[str, str, set]] = [
    ("empty body", "", set()),
    ("an open and a ticked line both count", L1 + "\n" + L2.replace("- [ ]", "- [x]") + "\n", {K1, K2}),
    ("a CRLF body edited on the web", (L1 + "\r\n" + L2 + "\r\n"), {K1, K2}),
    ("the tracker tag is not an entry", lt.new_body(), set()),
    ("an entry comment mid-line is not an entry", "text <!-- flow3-low abc --> more", set()),
]
for name, body, want in KEY_ROWS:
    h.test_result("keys_in: " + name, lt.keys_in(body) == want, repr(lt.keys_in(body)))
h.test_result("is_tracker: a new body is a tracker", lt.is_tracker(lt.new_body()))
h.test_result("is_tracker: naming the tag without the comment is not", not lt.is_tracker("flow3-low-tracker"))
h.test_result("new_body has no checklist line yet", lt.keys_in(lt.new_body()) == set() and "- [" not in lt.new_body())
h.test_result("fits: at the limit yes, over it no", lt.fits("x" * lt.MAX_BODY) and not lt.fits("x" * (lt.MAX_BODY + 1)))

# ---- add_entries: one row per case ---------------------------------------------------------------------
TICKED = L1.replace("- [ ]", "- [x]")
# (name, body, lines, expected body)
ADD_ROWS: List[Tuple[str, str, List[str], str]] = [
    ("to a new body: appended after the tag", lt.new_body(), [L1], lt.new_body() + "\n" + L1 + "\n"),
    ("to an empty body", "", [L1], L1 + "\n"),
    ("after the last checklist line, before trailing text", "Intro\n- [ ] x\n" + L1 + "\nfooter\n", [L2],
     "Intro\n- [ ] x\n" + L1 + "\n" + L2 + "\nfooter\n"),
    ("a key already present adds nothing (body unchanged)", "Intro\n" + L1 + "\n", [L1], "Intro\n" + L1 + "\n"),
    ("a ticked line's key counts as present", "Intro\n" + TICKED + "\n", [L1], "Intro\n" + TICKED + "\n"),
    ("a key repeated in the lines is added once", "Intro\n", [L1, L1], "Intro\n\n" + L1 + "\n"),
    ("a line with no entry comment is left out", "Intro\n", ["- [ ] no key"], "Intro\n"),
]
for name, body, lines, want in ADD_ROWS:
    got = lt.add_entries(body, lines)
    h.test_result("add_entries: " + name, got == want, repr(got))
h.test_result("add_entries: nothing new returns the very same body",
              lt.add_entries("B\n" + L1, [L1]) == "B\n" + L1)


# ---- low_tracker_issue against LocalProvider ------------------------------------------------------------
def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True).stdout.strip()


def make_repo(name: str) -> Tuple[Path, LocalProvider]:
    origin = TMP / "origins" / name / ("%s.git" % name)
    origin.mkdir(parents=True)
    sh(["git", "init", "-q", "--bare"], origin)
    clone = TMP / "clones" / name
    clone.mkdir(parents=True)
    sh(["git", "init", "-q"], clone)
    sh(["git", "remote", "add", "origin", str(origin)], clone)
    return clone, LocalProvider(origin, name)


def issue_numbers(prov: LocalProvider) -> List[int]:
    return sorted(int(p.stem) for p in (prov.data / "issues").glob("*.md"))


root, prov = make_repo("one")
got = lti.add(prov, root, [L1])
state = lti.state_path(root)
tracker = prov.get_issue(got.number)
h.test_result("add: the first use creates the tracker, adds the line and records the number",
              issue_numbers(prov) == [got.number] and tracker.title == lt.TRACKER_TITLE
              and lt.is_tracker(tracker.body) and lt.keys_in(tracker.body) == {K1} and got.added == {K1}
              and got.present == frozenset() and state is not None and state.is_file()
              and str(got.number) in state.read_text(), repr(got) + tracker.body)
again = lti.add(prov, root, [L1, L2])
body = prov.get_issue(got.number).body
h.test_result("add: the same key again adds nothing; a new key is added; no second tracker",
              again.number == got.number and again.present == {K1} and again.added == {K2}
              and body.count(K1) == 1 and lt.keys_in(body) == {K1, K2} and issue_numbers(prov) == [got.number],
              repr(again) + body)
prov.edit_issue_body(got.number, body.replace("- [ ]", "- [x]"))
third = lti.add(prov, root, [L1, L2])
h.test_result("add: ticked lines count as present: nothing is re-added",
              third.added == frozenset() and third.present == {K1, K2}
              and prov.get_issue(got.number).body == body.replace("- [ ]", "- [x]"), repr(third))

# The recorded number is used without search; a closed or no-longer-tracker issue falls back to search, then create.
root2, prov2 = make_repo("two")
first = prov2.create_issue("Unrelated", "nothing")
found = prov2.create_issue("Hand-made tracker", lt.new_body())
got2 = lti.add(prov2, root2, [L1])
h.test_result("add: with no record, an existing open tracker is found by search and recorded",
              got2.number == found and issue_numbers(prov2) == [first, found]
              and lti.state_path(root2).read_text().strip() == '{"number": %d}' % found, repr(got2))
prov2.close_issue(found)
got3 = lti.add(prov2, root2, [L2])
h.test_result("add: a recorded tracker that was closed is replaced by a new one, which is recorded",
              got3.number not in (first, found) and got3.added == {K2}
              and str(got3.number) in lti.state_path(root2).read_text(), repr(got3))


class Flaky(LocalProvider):
    """Drops the first `drops` body edits, and can fail a named call."""

    def __init__(self, origin: Path, repo: str, drops: int = 0, fail: str = "") -> None:
        super().__init__(origin, repo)
        self.drops = drops
        self.fail = fail
        self.edits = 0

    def edit_issue_body(self, number: int, body: str) -> None:
        if self.fail == "edit":
            raise ProviderError("no network")
        self.edits += 1
        if self.edits <= self.drops:
            return
        super().edit_issue_body(number, body)

    def find_tracker(self) -> Optional[Any]:
        if self.fail == "find":
            raise NotImplementedError
        return super().find_tracker()


def raised(fn: Any) -> Optional[BaseException]:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - the test inspects the type
        return exc
    return None


root3, _p3 = make_repo("three")
fl = Flaky(_p3.origin, "three", drops=1)
got4 = lti.add(fl, root3, [L1])
h.test_result("add: a write that does not read back is retried once and then lands",
              fl.edits == 2 and lt.keys_in(fl.get_issue(got4.number).body) == {K1} and got4.added == {K1}, repr(got4))
fl2 = Flaky(_p3.origin, "three", drops=5)
err = raised(lambda: lti.add(fl2, root3, [L2]))
h.test_result("add: a write that never reads back gives up after one retry with TrackerError",
              isinstance(err, lti.TrackerError) and fl2.edits == 2, repr(err))
err = raised(lambda: lti.add(Flaky(_p3.origin, "three", fail="edit"), root3, [L2]))
h.test_result("add: a provider failure is raised as ProviderError", isinstance(err, ProviderError), repr(err))
root4, _p4 = make_repo("four")
err = raised(lambda: lti.add(Flaky(_p4.origin, "four", fail="find"), root4, [L2]))
h.test_result("add: a provider with no tracker search raises NotImplementedError", isinstance(err, NotImplementedError),
              repr(err))
big = [lt.entry_line(finding_key("f.py", "nit %d" % i), "x" * 500, "f.py", None, "f", None) for i in range(200)]
before = prov.get_issue(got.number).body
err = raised(lambda: lti.add(prov, root, big))
h.test_result("add: lines that would not fit raise TrackerError and leave the body as it was",
              isinstance(err, lti.TrackerError) and prov.get_issue(got.number).body == before, repr(err))
norigin = TMP / "clones" / "no-origin"
norigin.mkdir(parents=True)
sh(["git", "init", "-q"], norigin)
err = raised(lambda: lti.add(prov, norigin, [L1]))
h.test_result("add: a repo with no origin raises TrackerError", isinstance(err, lti.TrackerError), repr(err))


# ---- concurrency: two adds at once both land on one tracker -------------------------------------------------
class Slow(LocalProvider):
    """Widens the read-to-write window so an unlocked add would lose the other's line."""

    def get_issue(self, number: int) -> Issue:
        got = super().get_issue(number)
        threading.Event().wait(0.05)
        return got


root5, _p5 = make_repo("five")
keys = [finding_key("src/c%d.py" % i, "Nit %d" % i) for i in range(6)]
lines5 = [lt.entry_line(k, "Nit", "src/c.py", None, "flow-%d" % i, None) for i, k in enumerate(keys)]
errors: List[BaseException] = []


def worker(i: int) -> None:
    try:
        lti.add(Slow(_p5.origin, "five"), root5, [lines5[i]])
    except BaseException as exc:  # noqa: BLE001
        errors.append(exc)


threads = [threading.Thread(target=worker, args=(i,)) for i in range(len(lines5))]
for t in threads:
    t.start()
for t in threads:
    t.join(60)
trackers = [n for n in issue_numbers(_p5) if lt.is_tracker(_p5.get_issue(n).body)]
h.test_result("concurrency: six adds at once all land, on one tracker",
              not errors and len(trackers) == 1 and lt.keys_in(_p5.get_issue(trackers[0]).body) == set(keys),
              repr(errors) + repr(trackers))

h.summarize_and_exit()
