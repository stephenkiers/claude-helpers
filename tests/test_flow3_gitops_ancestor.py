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


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def commit(repo, name):
    (repo / name).write_text(name + "\n")
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", name], repo)
    return sh(["git", "rev-parse", "HEAD"], repo)


from scripts.flow3 import gitops  # noqa: E402

h = Harness("Flow v3 gitops.is_ancestor")

repo = TMP / "anc"
sh(["git", "init", "-q", "-b", "main", str(repo)], TMP)
sh(["git", "config", "user.name", "t"], repo)
sh(["git", "config", "user.email", "t@example.invalid"], repo)
first = commit(repo, "a")
sh(["git", "checkout", "-q", "-b", "side"], repo)
side = commit(repo, "b")
sh(["git", "checkout", "-q", "main"], repo)
tip = commit(repo, "c")

cases = [
    ("ancestor", (first, "main"), "yes"),
    ("same commit", (tip, "main"), "yes"),
    ("non-ancestor commit", (side, "main"), "no"),
    ("descendant is not ancestor", (tip, first), "no"),
    ("unknown sha", ("0" * 40, "main"), "error"),
    ("missing ref", (first, "no-such-ref"), "error"),
]
for label, (commit_sha, ref), want in cases:
    got = gitops.is_ancestor(repo, commit_sha, ref)
    h.test_result("is_ancestor: " + label, got == want, "got %r want %r" % (got, want))

h.summarize_and_exit()
