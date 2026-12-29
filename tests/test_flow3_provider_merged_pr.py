#!/usr/bin/env python3

import _test_harness  # noqa: F401  (isolates direct runs)
import json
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
from scripts.flow3 import provider, repoconfig  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402

h = Harness("Flow v3 LocalProvider.merged_pr")
CFG = repoconfig.parse("provider: local\ncheck: {full: 'true'}\n")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


origin = TMP / "origin.git"
clone = TMP / "clone"
sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
sh(["git", "config", "user.name", "t"], clone)
sh(["git", "config", "user.email", "t@example.invalid"], clone)
(clone / "base.txt").write_text("base\n")
sh(["git", "add", "-A"], clone)
sh(["git", "commit", "-q", "-m", "init"], clone)
sh(["git", "push", "-q", "origin", "main"], clone)
sh(["git", "remote", "set-head", "origin", "main"], clone)
sh(["git", "checkout", "-q", "-b", "feat"], clone)
(clone / "f.txt").write_text("feature\n")
sh(["git", "add", "-A"], clone)
sh(["git", "commit", "-q", "-m", "feature"], clone)
sh(["git", "push", "-q", "origin", "feat"], clone)
head = sh(["git", "rev-parse", "HEAD"], clone)

prov = provider.for_repo(clone, CFG)
n_merged = prov.create_issue("Merged one", "body")      # closed by a merged PR
n_open = prov.create_issue("Open PR one", "body")       # named by an open PR only
n_none = prov.create_issue("No PR", "body")             # no PR at all
n_broken = prov.create_issue("Broken record", "body")   # merged PR record without merge_sha

pr = prov.open_pr("feat", "main", "Feature", "Closes #%d" % n_merged)
prov.merge_pr(pr.number, head, "Feature")
main_tip = sh(["git", "rev-parse", "main"], origin)
h.test_result("merged_pr returns the merge sha of the PR that closes N",
              prov.merged_pr(n_merged) == main_tip, str(prov.merged_pr(n_merged)))

prs = origin / "flow3" / "prs"
(prs / "50.json").write_text(json.dumps({"number": 50, "url": "local://x/pr/50", "branch": "nope", "base": "main",
                                         "title": "t", "body": "Closes #%d" % n_open, "state": "open"}))
h.test_result("merged_pr is None when the closing PR is not merged", prov.merged_pr(n_open) is None)
h.test_result("merged_pr is None when no PR closes N", prov.merged_pr(n_none) is None)

(prs / "51.json").write_text(json.dumps({"number": 51, "url": "local://x/pr/51", "branch": "nope", "base": "main",
                                         "title": "t", "body": "Closes #%d" % n_broken, "state": "merged"}))
try:
    prov.merged_pr(n_broken)
    ok = False
except ProviderError:
    ok = True
h.test_result("merged_pr raises ProviderError for a merged record without merge_sha", ok)

issues = origin / "flow3" / "issues"
(issues / "70.md").write_text("# Hand written\n\nBlocked by #4\nRequires: #5, #6\n")
h.test_result("get_issue depends_on parses 'Blocked by #N' and 'Requires: #N'",
              set(prov.get_issue(70).depends_on) == {4, 5, 6}, str(prov.get_issue(70).depends_on))

h.summarize_and_exit()
