#!/usr/bin/env python3

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import provider  # noqa: E402

h = Harness("Flow v3 provider dependency parsing")

CASES = [
    ("comma list", "Depends on: #4, #5", (4, 5)),
    ("two lines, blocked by", "Depends on #12, #13\nblocked by: #14", (12, 13, 14)),
    ("uppercase, and, trailing period", "DEPENDS ON #7 and #8.", (7, 8)),
    ("repeat on two lines", "Depends on: #3\nblocked by #3", (3,)),
    ("bare #3 repeated is not a dependency line", "#3\n#3", ()),
    ("prose after depends on", "Depends on whether #5 lands first", ()),
    ("trailing words", "Depends on: #6 because of the schema", ()),
    ("quoted line", "> Depends on: #6", ()),
    ("backtick fence", "```\nDepends on: #9\n```", ()),
    ("tilde fence", "~~~\nDepends on: #9\n~~~", ()),
    ("line after a closed fence counts", "```\nDepends on: #9\n```\nDepends on: #2", (2,)),
    ("CRLF line endings", "Depends on: #4, #5\r\nblocked by #6\r\n", (4, 5, 6)),
]
for name, body, want in CASES:
    got = provider.dependency_numbers(body)
    h.test_result("dependency_numbers: " + name, got == want, "%r -> %r, wanted %r" % (body, got, want))

# A local issue keeps the explicit dependencies and ignores prose that merely starts with "Depends on".
prov = provider.LocalProvider(TMP / "origin", "local/test")
num = prov.create_issue("Child", "Depends on whether #5 lands\n\nMore.", depends_on=[3, 4])
got = prov.get_issue(num).depends_on
h.test_result("LocalProvider issue reads back only its real dependencies", got == (3, 4), repr(got))

h.summarize_and_exit()
