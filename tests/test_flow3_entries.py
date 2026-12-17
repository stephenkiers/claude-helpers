#!/usr/bin/env python3
"""#1237: path normalisation, root-anchored './NAME' entries, unclosed notes and shape checks. Pure functions only."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import entries  # noqa: E402

h = Harness("flow3 entries normalisation and root anchor (#1237)")

SRC = ["src/a.py", "docs/x.md"]
ROOT_README = ["docs/README.md", "src/a.py"]
TWO_CONFTEST = ["a/conftest.py", "b/conftest.py"]

# normalisation: every spelling of one path resolves to the form git reports
for raw in ["src/./a.py", "src//a.py", "src\\a.py"]:
    got = entries.resolve_entry(raw, SRC)
    h.test_result(f"normalise: {raw!r} resolves to ('src/a.py',)",
                  isinstance(got, entries.Resolved) and got.paths == ("src/a.py",), repr(got))

got = entries.resolve_entry("docs//", SRC)
h.test_result("normalise: 'docs//' resolves to 'docs/'",
              isinstance(got, entries.Resolved) and got.paths == ("docs/",), repr(got))

got = entries.resolve_entry(".", SRC)
h.test_result("normalise: '.' names no path (Unresolved)", isinstance(got, entries.Unresolved), repr(got))

for raw in ["src//new.py", "src/./new.py", "src\\new.py"]:
    got = entries.entry_error(raw, SRC)
    h.test_result(f"normalise: entry_error accepts {raw!r} as src/new.py", got is None, repr(got))

h.test_result("normalise: split_entry cleans every piece",
              entries.split_entry("src//a.py, ./docs/x.md") == ["src/a.py", "docs/x.md"],
              repr(entries.split_entry("src//a.py, ./docs/x.md")))

# root anchor: './NAME' is the root file, never a short name
got = entries.resolve_entry("./README.md", ROOT_README)
h.test_result("root anchor: './README.md' with docs/README.md tracked is the root file",
              isinstance(got, entries.Resolved) and got.paths == ("README.md",), repr(got))

h.test_result("root anchor: entry_error('./README.md') is None",
              entries.entry_error("./README.md", ROOT_README) is None, repr(entries.entry_error("./README.md", ROOT_README)))

bare = entries.entry_error("README.md", ROOT_README)
h.test_result("root anchor: entry_error('README.md') names the short name and suggests './README.md'",
              bare is not None and "short name" in bare and "./README.md" in bare, repr(bare))

got = entries.resolve_entry("README.md", ROOT_README)
h.test_result("root anchor: a bare name still resolves to the nested file",
              isinstance(got, entries.Resolved) and got.paths == ("docs/README.md",), repr(got))

got = entries.resolve_entry("./conftest.py", ["tests/conftest.py"])
h.test_result("root anchor: './conftest.py' with tests/conftest.py tracked is conftest.py",
              isinstance(got, entries.Resolved) and got.paths == ("conftest.py",), repr(got))

got = entries.resolve_entry("./conftest.py", TWO_CONFTEST)
h.test_result("root anchor: './conftest.py' with two nested conftest.py is not Unresolved",
              isinstance(got, entries.Resolved) and got.paths == ("conftest.py",), repr(got))

got = entries.resolve_entry("conftest.py", TWO_CONFTEST)
h.test_result("root anchor: a bare conftest.py with two nested matches is still Unresolved",
              isinstance(got, entries.Unresolved), repr(got))

stored, bad = entries.resolve_all_stored(["./README.md"], ROOT_README)
h.test_result("root anchor: the stored form keeps './README.md'", stored == ["./README.md"] and not bad,
              repr((stored, bad)))
again, bad = entries.resolve_all_stored(stored, ROOT_README)
h.test_result("root anchor: a stored './README.md' resolves again to the root file, not the nested one",
              again == ["./README.md"] and not bad, repr((again, bad)))
stored, bad = entries.resolve_all_stored(["docs/README.md"], ROOT_README)
h.test_result("root anchor: a nested path is stored as written", stored == ["docs/README.md"] and not bad,
              repr((stored, bad)))

# unclosed note: the rest of the entry is kept, so it is not a path
got = entries.resolve_entry("src/a.py (new, src/b.py", ["src/a.py", "src/b.py"])
h.test_result("unclosed note: 'src/a.py (new, src/b.py' is Unresolved, not Resolved",
              isinstance(got, entries.Unresolved), repr(got))

# shape_error: one plain new file, never a glob or a directory
for raw, want in [("tests/test_*.py", True), ("tests/new/", True), ("tests/test_new.py", False),
                  ("tests/test_?.py", True), ("tests/[ab].py", True), ("app/[id]/page.test.tsx", False)]:
    got = entries.shape_error(raw, [])
    h.test_result(f"shape: {raw!r} {'is rejected' if want else 'is accepted'}", (got is not None) is want, repr(got))

h.summarize_and_exit()
