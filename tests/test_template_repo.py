#!/usr/bin/env python3
"""Tests for tests/_template_repo.py: a copied sandbox behaves like one built the long way."""

import _test_harness  # noqa: F401  (isolates direct runs)

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo, seeded_repo, template_count  # noqa: E402

TMP = Path(temp_dir(prefix="template-repo-")).resolve()
h = Harness("Shared template repo helper")


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


FILES = {"README.md": "hi\n", ".claude/flow.yaml": "provider: local\n"}

sha1 = seeded_repo(TMP, TMP / "a-origin.git", TMP / "a", FILES, set_head=True)
sha2 = seeded_repo(TMP, TMP / "b-origin.git", TMP / "b", FILES, set_head=True)
h.test_result("two cases with the same content share one template and its sha",
              sha1 == sha2 and template_count() == 1)
h.test_result("the template lives under the suite's temp dir", (TMP / ".templates").is_dir())
h.test_result("each copy's origin url is its own origin",
              git(TMP / "a", "remote", "get-url", "origin") == str(TMP / "a-origin.git")
              and git(TMP / "b", "remote", "get-url", "origin") == str(TMP / "b-origin.git"))
h.test_result("the commit is pushed to the copied origin",
              git(TMP / "a-origin.git", "rev-parse", "main") == sha1)
h.test_result("set_head leaves origin/HEAD pointing at main",
              git(TMP / "a", "symbolic-ref", "refs/remotes/origin/HEAD") == "refs/remotes/origin/main")
h.test_result("the user config is copied", git(TMP / "a", "config", "user.name") == "t")
h.test_result("the working tree holds the files", (TMP / "a" / ".claude" / "flow.yaml").read_text() == "provider: local\n"
              and git(TMP / "a", "status", "--porcelain") == "")

(TMP / "a" / "x.txt").write_text("x\n")
git(TMP / "a", "add", "-A")
git(TMP / "a", "commit", "-q", "-m", "x")
git(TMP / "a", "push", "-q", "origin", "main")
h.test_result("a push from one copy reaches only that copy's origin, never the other or the template",
              git(TMP / "a-origin.git", "rev-parse", "main") != sha1
              and git(TMP / "b-origin.git", "rev-parse", "main") == sha1
              and all(git(p, "rev-parse", "main") == sha1 for p in (TMP / ".templates").glob("*/origin.git")))

seeded_repo(TMP, TMP / "c-origin.git", TMP / "c", {"README.md": "other\n"})
h.test_result("other content gets its own template", template_count() == 2)
h.test_result("without set_head there is no origin/HEAD",
              subprocess.run(["git", "symbolic-ref", "-q", "refs/remotes/origin/HEAD"], cwd=str(TMP / "c")).returncode != 0)

d1 = fresh_repo(TMP, TMP / "d-origin.git", TMP / "d", {"a.txt": "case d\n"}, set_head=True)
d2 = fresh_repo(TMP, TMP / "e-origin.git", TMP / "e", {"a.txt": "case e\n"})
h.test_result("fresh_repo commits per-case content in the copy, with its own sha",
              d1 != d2 and git(TMP / "d-origin.git", "rev-parse", "main") == d1
              and (TMP / "e" / "a.txt").read_text() == "case e\n")
h.test_result("fresh_repo shares one empty template", template_count() == 3)
h.test_result("fresh_repo sets origin to the case's own origin",
              git(TMP / "e", "remote", "get-url", "origin") == str(TMP / "e-origin.git"))

h.summarize_and_exit()
