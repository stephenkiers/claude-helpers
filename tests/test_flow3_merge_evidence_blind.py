#!/usr/bin/env python3

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import merge_evidence  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402

h = Harness("Flow v3 merge_evidence")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


origin = TMP / "origin.git"
clone = TMP / "clone"
sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
sh(["git", "config", "user.name", "t"], clone)
sh(["git", "config", "user.email", "t@example.invalid"], clone)
(clone / "a.txt").write_text("a\n")
sh(["git", "add", "-A"], clone)
sh(["git", "commit", "-q", "-m", "init"], clone)
sh(["git", "push", "-q", "origin", "main"], clone)
sha = sh(["git", "rev-parse", "HEAD"], clone)


class FakeProvider:
    def __init__(self, table):
        self.table = table

    def merged_pr(self, number):
        v = self.table[number]
        if isinstance(v, Exception):
            raise v
        return v


prov = FakeProvider({
    1: sha,                          # merged into origin/main
    2: None,                         # no merged PR
    3: ProviderError("lookup down"),  # lookup fails
    4: "0" * 40,                     # sha git does not know
    5: sha,                          # still processed after the failures
})
out = merge_evidence.merge_evidence(prov, clone, "main", [1, 2, 3, 4, 5])
h.test_result("merged holds the issues whose sha is on origin/main",
              sorted(out["merged"]) == [1, 5], str(out))
h.test_result("issue with no merged PR is absent from both",
              2 not in out["merged"] and 2 not in out["unverified"], str(out))
h.test_result("failing lookup and unknown sha are unverified with a reason",
              set(out["unverified"]) == {3, 4} and all(out["unverified"][n] for n in (3, 4)), str(out))

h.summarize_and_exit()
