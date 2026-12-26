#!/usr/bin/env python3
"""GithubProvider.get_issue (fake gh) reads depends_on exactly as LocalProvider does for the same body."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-ghdep-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402
from scripts.flow3.provider import GithubProvider, LocalProvider  # noqa: E402

h = Harness("Flow v3 github provider depends_on")
FIXTURE = TMP / "fixture.json"
FAKE_GH = '''#!/usr/bin/env python3
import os, sys
sys.stdout.write(open(os.environ["FAKE_GH_BODY_FILE"]).read())
'''
gh = TMP / "gh"
gh.write_text(FAKE_GH)
gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
os.environ["FAKE_GH_BODY_FILE"] = str(FIXTURE)
os.environ["FLOW3_GH_BIN"] = str(gh)

github = GithubProvider("example-org/example-repo")
local = LocalProvider(TMP / "origin", "local/test")

CASES = [
    ("existing body", "Intro\nDepends on #12, #13\nblocked by: #14\nbody #99 not a dep", (12, 13, 14)),
    ("Blocked by #2", "Blocked by #2", (2,)),
    ("prose after a reference adds nothing", "Depends on: #6 because of the schema", ()),
    ("fenced line adds nothing", "```\nDepends on: #9\n```\nBlocked by #2", (2,)),
    ("tilde fenced line adds nothing", "~~~\nBlocked by #9\n~~~", ()),
]
for name, body, want in CASES:
    FIXTURE.write_text(json.dumps({"number": 5, "title": "t", "state": "OPEN", "body": body}))
    from_github = github.get_issue(5).depends_on
    from_local = local.get_issue(local.create_issue("t", body)).depends_on
    h.test_result("github depends_on: " + name, from_github == want, "%r wanted %r" % (from_github, want))
    h.test_result("github matches local: " + name, from_github == from_local,
                  "github %r local %r" % (from_github, from_local))

h.summarize_and_exit()
