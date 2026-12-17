#!/usr/bin/env python3
"""
Table test for review_route.named_files (#1237): a triage `files` entry written as prose (a comma list with a note)
is split into plain paths, and a plain path comes back unchanged.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.steps import review_route as rr  # noqa: E402

h = Harness("Flow v3 review routing: file entries")

FINDING = {"id": "r0-1", "file": "src/z.py"}
# (name, triage files, expected)
ROWS: List[Tuple[str, List[str], List[str]]] = [
    ("a comma list with a note is split into plain paths", ["src/a.py, docs/adr (the ADR)"], ["src/a.py", "docs/adr"]),
    ("a plain path is unchanged", ["src/a.py"], ["src/a.py"]),
]
for name, files, want in ROWS:
    got = rr.named_files({"files": files}, FINDING)
    h.test_result("named_files: " + name, got == want, str(got))

h.summarize_and_exit()
