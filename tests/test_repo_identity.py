#!/usr/bin/env python3
"""repo_identity (scripts/workflow/repo_identity.py) agrees with flow3's repo_key and config_home (#605)."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="repo-identity-")).resolve()
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
for _name in ("FLOW3_HOME", "FLOW3_CONFIG_HOME", "CLAUDE_CHECK_QUEUE_DIR"):
    os.environ.pop(_name, None)

from scripts.flow3 import paths, repoconfig  # noqa: E402
from scripts.workflow import check_queue as cq  # noqa: E402
from scripts.workflow import repo_identity  # noqa: E402

h = Harness("Repo identity")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def set_env(**values):
    for name in ("FLOW3_HOME", "FLOW3_CONFIG_HOME", "CLAUDE_CHECK_QUEUE_DIR"):
        os.environ.pop(name, None)
    for name, value in values.items():
        os.environ[name] = str(value)


# ---- repo_key parity ---------------------------------------------------------------------------------
repo = TMP / "widgets"
sh(["git", "init", "-q", str(repo)], TMP)
sh(["git", "remote", "add", "origin", "git@github.com:acme/widgets.git"], repo)

URLS = [
    ("ssh scp-style", "git@github.com:acme/widgets.git"),
    ("https with .git", "https://github.com/acme/widgets.git"),
    ("https without .git", "https://github.com/acme/widgets"),
    ("trailing slash", "https://github.com/acme/widgets.git/"),
]
for name, url in URLS:
    sh(["git", "remote", "set-url", "origin", url], repo)
    want = repoconfig.repo_key(repo)
    got = repo_identity.repo_key(repo)
    strict = repo_identity.repo_key(repo, strict=True)
    h.test_result("repo_key matches flow3 for %s" % name, got == want and strict == want,
                  "got %r strict %r want %r" % (got, strict, want))

origin = TMP / "owners" / "proj.git"
origin.parent.mkdir()
sh(["git", "init", "--bare", "-q", str(origin)], TMP)
shared = TMP / "shared-clone"
sh(["git", "clone", "-q", "--shared", str(origin), str(shared)], TMP)
want = repoconfig.repo_key(shared)
h.test_result("repo_key matches flow3 for a local path from clone --shared",
              repo_identity.repo_key(shared) == want and repo_identity.repo_key(shared, strict=True) == want,
              "got %r want %r" % (repo_identity.repo_key(shared), want))

plain = TMP / "plainrepo"
sh(["git", "init", "-q", str(plain)], TMP)
h.test_result("no origin: strict gives None", repo_identity.repo_key(plain, strict=True) is None)
h.test_result("no origin: non-strict gives the directory name, like flow3",
              repo_identity.repo_key(plain) == "plainrepo" == repoconfig.repo_key(plain),
              str(repo_identity.repo_key(plain)))

# ---- config_home parity ------------------------------------------------------------------------------
set_env(FLOW3_CONFIG_HOME=TMP / "cfg")
h.test_result("config_home: FLOW3_CONFIG_HOME", repo_identity.config_home() == paths.config_home() == TMP / "cfg",
              str(repo_identity.config_home()))
set_env(FLOW3_HOME=TMP / "state" / "flow3")
h.test_result("config_home: FLOW3_HOME only",
              repo_identity.config_home() == paths.config_home() == TMP / "state" / "claude-helpers",
              str(repo_identity.config_home()))
h.test_result("queue_root is config_home/check-queue with FLOW3_HOME only",
              cq.queue_root() == repo_identity.config_home() / "check-queue", str(cq.queue_root()))
set_env()
h.test_result("config_home: neither set",
              repo_identity.config_home() == paths.config_home() == TMP / "home" / ".claude" / "claude-helpers",
              str(repo_identity.config_home()))
h.test_result("queue_root is config_home/check-queue with neither set",
              cq.queue_root() == repo_identity.config_home() / "check-queue", str(cq.queue_root()))
set_env(FLOW3_CONFIG_HOME=TMP / "cfg2")
h.test_result("queue_root is config_home/check-queue under FLOW3_CONFIG_HOME",
              cq.queue_root() == TMP / "cfg2" / "check-queue")

# ---- config_home never creates -----------------------------------------------------------------------
set_env(FLOW3_CONFIG_HOME=TMP / "never-cfg")
repo_identity.config_home()
h.test_result("config_home does not create FLOW3_CONFIG_HOME", not (TMP / "never-cfg").exists())
set_env(FLOW3_HOME=TMP / "never-state" / "flow3")
repo_identity.config_home()
h.test_result("config_home does not create the FLOW3_HOME tree", not (TMP / "never-state").exists())
set_env()
os.environ["HOME"] = str(TMP / "never-home")
repo_identity.config_home()
h.test_result("config_home does not create anything under HOME", not (TMP / "never-home").exists())
os.environ["HOME"] = str(TMP / "home")

# ---- origin URL is read once per config state (#speed) -------------------------------------------------
calls = []
_real_read = repo_identity._read_origin_url
repo_identity._read_origin_url = lambda r: (calls.append(1), _real_read(r))[1]
try:
    cached = TMP / "cached"
    sh(["git", "init", "-q", str(cached)], TMP)
    sh(["git", "remote", "add", "origin", "git@github.com:acme/one.git"], cached)
    first = [repo_identity.repo_key(cached) for _ in range(3)]
    h.test_result("repeat repo_key calls read origin once", len(calls) == 1 and set(first) == {"acme.one"},
                  (len(calls), first))
    sh(["git", "remote", "set-url", "origin", "git@github.com:acme/twin.git"], cached)
    h.test_result("a remote edit is seen on the next call", repo_identity.repo_key(cached) == "acme.twin",
                  repo_identity.repo_key(cached))
    sh(["git", "remote", "remove", "origin"], cached)
    h.test_result("a removed origin is seen on the next call", repo_identity._origin_url(cached) == "")
    sh(["git", "-C", str(cached), "-c", "user.name=t", "-c", "user.email=t@x.invalid", "commit", "-q",
        "--allow-empty", "-m", "i"], TMP)
    sh(["git", "remote", "add", "origin", "git@github.com:acme/wt.git"], cached)
    linked = TMP / "cached-linked"
    sh(["git", "worktree", "add", "-q", "-b", "side", str(linked)], cached)
    n = len(calls)
    k1 = repo_identity.repo_key(linked)
    sh(["git", "remote", "set-url", "origin", "git@github.com:acme/wt2.git"], cached)
    h.test_result("a linked worktree sees an edit made from the main checkout",
                  k1 == "acme.wt" and repo_identity.repo_key(linked) == "acme.wt2" and len(calls) > n,
                  (k1, repo_identity.repo_key(linked)))
finally:
    repo_identity._read_origin_url = _real_read

# common_dir_from_files answers without git and agrees with git; it declines what it cannot read.
def _git_common(path):
    out = subprocess.run(["git", "-C", str(path), "rev-parse", "--git-common-dir"], stdout=subprocess.PIPE,
                         universal_newlines=True, check=True).stdout.strip()
    p = Path(out)
    return str((p if p.is_absolute() else Path(path) / p).resolve())


h.test_result("common dir of a checkout matches git",
              repo_identity.common_dir_from_files(cached) == _git_common(cached))
h.test_result("common dir of a linked worktree is the main checkout's",
              repo_identity.common_dir_from_files(linked) == _git_common(cached) == _git_common(linked))
h.test_result("common dir of a plain folder is None", repo_identity.common_dir_from_files(TMP / "no-such-dir") is None)
(cached / "sub").mkdir(exist_ok=True)
h.test_result("common dir of a folder inside a repo is None (git decides)",
              repo_identity.common_dir_from_files(cached / "sub") is None)

# head_from_files and queue_key answer without git exactly what git would say.
def _git_head(path):
    return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], stdout=subprocess.PIPE,
                          universal_newlines=True, check=True).stdout.strip()


def _both_heads():
    return [(repo_identity.head_from_files(p), _git_head(p)) for p in (cached, linked)]


h.test_result("head of a branch matches git", all(a == b for a, b in _both_heads()), _both_heads())
sh(["git", "-c", "user.name=t", "-c", "user.email=t@x.invalid", "commit", "-q", "--allow-empty", "-m", "n"], linked)
sh(["git", "pack-refs", "--all"], cached)
h.test_result("a new commit and packed refs are both seen", all(a == b for a, b in _both_heads()), _both_heads())
sh(["git", "-c", "user.name=t", "-c", "user.email=t@x.invalid", "commit", "-q", "--allow-empty", "-m", "o"], linked)
h.test_result("a loose ref wins over a stale packed one", all(a == b for a, b in _both_heads()), _both_heads())
sh(["git", "checkout", "-q", "--detach"], linked)
h.test_result("a detached head matches git", all(a == b for a, b in _both_heads()), _both_heads())
sh(["git", "init", "-q", str(TMP / "unborn")], TMP)
h.test_result("an unborn branch is left to git", repo_identity.head_from_files(TMP / "unborn") is None)

(TMP / "alias").symlink_to(cached)
_paths = [cached, linked, TMP / "alias"]
_fast = [cq.queue_key(p) for p in _paths]
_real_common = repo_identity.common_dir_from_files
repo_identity.common_dir_from_files = lambda p: None
try:
    _slow = [cq.queue_key(p) for p in _paths]
finally:
    repo_identity.common_dir_from_files = _real_common
h.test_result("queue_key is the same read from files as asked of git", _fast == _slow and len(set(_fast)) == 1,
              (_fast, _slow))

_miscased = cached.parent / cached.name.swapcase()
if _miscased.is_dir():  # only a case-insensitive filesystem
    h.test_result("queue_key ignores the letter case the caller typed", cq.queue_key(_miscased) == cq.queue_key(cached),
                  (cq.queue_key(_miscased), cq.queue_key(cached)))

(TMP / "garbled").mkdir()
(TMP / "garbled" / ".git").write_bytes(b"gitdir: \xff\xfe\n")
h.test_result("undecodable .git metadata is left to git",
              repo_identity.common_dir_from_files(TMP / "garbled") is None
              and repo_identity.head_from_files(TMP / "garbled") is None)

h.summarize_and_exit()
