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
CASES += [
    ("tilde line inside a backtick fence does not close it",
     "```\n~~~\nDepends on: #9\n```\nDepends on: #2", (2,)),
    ("backtick line inside a four-tick fence does not close it",
     "````\n```\nDepends on: #9\n````\nblocked by #3", (3,)),
    ("closer shorter than the opener does not close it",
     "````\nDepends on: #9\n```\nDepends on: #8\n````\nDepends on: #2", (2,)),
    ("space-separated reference list", "Depends on #1 #2 #3", (1, 2, 3)),
]
for name, body, want in CASES:
    got = provider.dependency_numbers(body)
    h.test_result("dependency_numbers: " + name, got == want, "%r -> %r, wanted %r" % (body, got, want))

# A keyword line with trailing text is not a dependency (the gate does not apply), but it is reported as a
# near miss so it is not silently dropped.
NEAR = "Depends on #12 (needs the API)"
h.test_result("trailing text is not a dependency", provider.dependency_numbers(NEAR) == (),
              repr(provider.dependency_numbers(NEAR)))
h.test_result("trailing text is reported as a near miss",
              provider.dependency_near_misses(NEAR + "\nDepends on: #2") == (NEAR,),
              repr(provider.dependency_near_misses(NEAR + "\nDepends on: #2")))
h.test_result("fenced near miss is not reported",
              provider.dependency_near_misses("```\n" + NEAR + "\n```") == (),
              repr(provider.dependency_near_misses("```\n" + NEAR + "\n```")))

# Regex must not backtrack exponentially on a long space-separated list followed by other text.
import time  # noqa: E402
slow_body = "Depends on " + " ".join("#%d" % i for i in range(1, 31)) + " (see notes)"
started = time.monotonic()
slow_got = provider.dependency_numbers(slow_body)
elapsed = time.monotonic() - started
h.test_result("long reference list with trailing text returns quickly", elapsed < 2.0 and slow_got == (),
              "%.3fs, %r" % (elapsed, slow_got))

# A local issue keeps the explicit dependencies and ignores prose that merely starts with "Depends on".
prov = provider.LocalProvider(TMP / "origin", "local/test")
num = prov.create_issue("Child", "Depends on whether #5 lands\n\nMore.", depends_on=[3, 4])
got = prov.get_issue(num).depends_on
h.test_result("LocalProvider issue reads back only its real dependencies", got == (3, 4), repr(got))

h.summarize_and_exit()
