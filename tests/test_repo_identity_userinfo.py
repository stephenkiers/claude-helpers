#!/usr/bin/env python3
"""repo_identity strips URL userinfo up to the last '@' in the authority, so a password with '@' leaves no part behind (#605, r3-8)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="repo-identity-userinfo-")).resolve()
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
for _name in ("FLOW3_HOME", "FLOW3_CONFIG_HOME", "CLAUDE_CHECK_QUEUE_DIR"):
    os.environ.pop(_name, None)

from _test_harness import Harness  # noqa: E402

from scripts.workflow import repo_identity  # noqa: E402

h = Harness("Repo identity userinfo")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


repo = TMP / "widgets"
sh(["git", "init", "-q", str(repo)], TMP)
sh(["git", "remote", "add", "origin", "https://placeholder.invalid/x/y.git"], repo)

CASES = [
    ("password with '@' is fully stripped", "https://user:p@ss@host/o/n.git", "https://host/o/n.git"),
    ("token-only userinfo is stripped", "https://ghp_token@github.com/acme/widgets.git",
     "https://github.com/acme/widgets.git"),
    ("user:password is stripped", "https://user:pw@github.com/acme/widgets.git",
     "https://github.com/acme/widgets.git"),
    ("scp-style user@ is stripped", "git@github.com:acme/widgets.git", "github.com:acme/widgets.git"),
    ("local path containing '@' is unchanged", "/home/a@b/repo.git", "/home/a@b/repo.git"),
    ("trailing slash is removed", "https://user:tok@github.com/acme/widgets/", "https://github.com/acme/widgets"),
]
for name, url, want_url in CASES:
    sh(["git", "remote", "set-url", "origin", url], repo)
    got_url = repo_identity._origin_url(repo)
    h.test_result(name, got_url == want_url, "got %r want %r" % (got_url, want_url))

sh(["git", "remote", "set-url", "origin", "https://user:p@ss@host/o/n.git"], repo)
key = repo_identity.repo_key(repo, strict=True)
h.test_result("password with '@': repo key is owner.name with no password fragment",
              key == "o.n", "key %r" % (key,))

h.summarize_and_exit()
