#!/usr/bin/env python3
"""Unit-file entries (#1237): resolving, rejecting and spotting dead entries. Pure functions only."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import entries  # noqa: E402

h = Harness("flow3 unit-file entries (#1237)")

TRACKED = [
    "docs/adr/0001-first.md",
    "docs/My Notes.md",
    "docs/plan (draft).md",
    "src/a.rs",
    "src/main.py",
    "pkg/b.rs",
    "pkg/x/mod.rs",
    "pkg/y/mod.rs",
    "tests/test_a.py",
    "tests/test_old.py",
    "app/(auth)/page.tsx",
    "app/layout.tsx",
]

# resolve_entry: (raw, existing, expected paths, expected rewritten or None when not specified)
RESOLVES = [
    ("docs/adr (ADR-NNNN file holding the amendment)", False, ("docs/adr/",), True),
    ("src/a.rs (adds x, y)", False, ("src/a.rs",), True),
    ("tests/test_a.py, test_old.py (test mod)", False, ("tests/test_a.py", "tests/test_old.py"), True),
    ("b.rs", False, ("pkg/b.rs",), True),
    ("docs/My Notes.md", False, ("docs/My Notes.md",), False),
    ("docs/plan (draft).md", False, ("docs/plan (draft).md",), False),
    ("app/(auth)/page.tsx", False, ("app/(auth)/page.tsx",), False),
    ("app/(auth)", False, ("app/(auth)/",), None),
    ("src/*.py", False, ("src/*.py",), None),
    ("`docs/adr/0030-x.md`", False, ("docs/adr/0030-x.md",), None),
    ("./src/new.py", False, ("src/new.py",), None),
    ("lib/new/thing.py", False, ("lib/new/thing.py",), None),
]
for raw, existing, paths, rewritten in RESOLVES:
    got = entries.resolve_entry(raw, TRACKED, existing=existing)
    ok = isinstance(got, entries.Resolved) and got.paths == paths
    if rewritten is not None:
        ok = ok and got.rewritten is rewritten
    h.test_result(f"T1: {raw!r} resolves to {paths}", ok, repr(got))

# (raw, existing, strings the reason must name)
UNRESOLVED = [
    ("mod.rs", False, ("pkg/x/mod.rs", "pkg/y/mod.rs")),
    ("the ADR file", False, ()),
    ("(see notes)", False, ()),
    ("lib/new/thing.py", True, ()),
    ("/etc/passwd", False, ()),
    ("../x", False, ()),
]
for raw, existing, named in UNRESOLVED:
    got = entries.resolve_entry(raw, TRACKED, existing=existing)
    ok = isinstance(got, entries.Unresolved) and all(n in got.reason for n in named)
    h.test_result(f"T1: {raw!r} (existing={existing}) is unresolved", ok, repr(got))

# entry_error: (raw, existing, acceptable)
CHECKS = [
    ("src/a.rs, pkg/b.rs", False, False),
    ("src/a.rs (test mod)", False, False),
    ("the ADR file", False, False),
    ("tests/new test.py", False, False),
    ("`src/new.py`", False, False),
    ("b.rs", False, False),
    ("/etc/passwd", False, False),
    ("../x", False, False),
    ("src/../../x", False, False),
    ("src/a.rs", False, True),
    ("docs/adr", False, True),
    ("docs/adr/", False, True),
    ("src/*.py", False, True),
    ("docs/My Notes.md", False, True),
    ("docs/plan (draft).md", False, True),
    ("app/(auth)/page.tsx", False, True),
    ("src/newtool", False, True),
    ("lib/new/deep/mod.py", False, True),
    ("tests/test_new_*.py", False, True),
    ("src/a.rs", True, True),
    ("src/*.py", True, True),
    ("src/missing.py", True, False),
    ("nothing/*.py", True, False),
]
for raw, existing, acceptable in CHECKS:
    got = entries.entry_error(raw, TRACKED, existing=existing)
    verb = "accepts" if acceptable else "rejects"
    h.test_result(f"T2: entry_error (existing={existing}) {verb} {raw!r}", (got is None) is acceptable, repr(got))

for raw, acceptable in [("docs/My Notes.md", True), ("tests/test_new.py", True),
                        ("a.py, b.py", False), ("tests/new test.py", False)]:
    got = entries.shape_error(raw, TRACKED)
    verb = "accepts" if acceptable else "rejects"
    h.test_result(f"T2: shape_error {verb} {raw!r}", (got is None) is acceptable, repr(got))

prose = "docs/adr (ADR-NNNN file holding the amendment)"
got = entries.dead_entries(["src/a.rs", "docs/adr/", "src/*.py", prose, "gone.py"], TRACKED)
h.test_result("T2: dead_entries returns only the entries that match no path", got == [prose, "gone.py"], repr(got))

h.summarize_and_exit()
