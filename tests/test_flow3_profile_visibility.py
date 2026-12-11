#!/usr/bin/env python3
"""Tests for scripts/flow3/profile.py: remote visibility, the push guard and GitHub URL parsing.

No network: `gh` is a fake script on PATH, and SSH pushes go through a fake ssh that serves a local bare repo.
"""

import os
import shutil
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["GIT_TERMINAL_PROMPT"] = "0"
for _who in ("AUTHOR", "COMMITTER"):
    os.environ["GIT_%s_NAME" % _who] = "Test"
    os.environ["GIT_%s_EMAIL" % _who] = "test@example.com"
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import profile  # noqa: E402

h = Harness("Flow v3 profile visibility and push")


def script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


GH_LOG = TMP / "gh.log"
SSH_LOG = TMP / "ssh.log"
FAKE_BIN = TMP / "bin"
NO_GH_BIN = TMP / "bin-no-gh"
# Only shell builtins, so the fake works whatever PATH is.
script(FAKE_BIN / "gh", 'echo "$@" >> "%s"\nprintf "%%s\\n" "$FAKE_GH_OUT"\nexit "$FAKE_GH_EXIT"\n' % GH_LOG)
script(NO_GH_BIN / "git", 'exec "%s" "$@"\n' % shutil.which("git"))
ORIGINAL_PATH = os.environ["PATH"]
os.environ["PATH"] = str(FAKE_BIN) + os.pathsep + ORIGINAL_PATH


def fake_gh(out, code=0):
    os.environ["FAKE_GH_OUT"] = out
    os.environ["FAKE_GH_EXIT"] = str(code)
    GH_LOG.write_text("")


def visibility_json(value):
    return '{"visibility":"%s"}' % value


def git(root, *args):
    return subprocess.run(["git", "-C", str(root)] + list(args), check=True,
                          capture_output=True, text=True).stdout.strip()


def repo(name, url=None, pushurl=None):
    root = TMP / name
    root.mkdir()
    git(root, "init", "-q")
    if url:
        git(root, "remote", "add", "origin", url)
    if pushurl:
        git(root, "config", "remote.origin.pushurl", pushurl)
    return root


def state_of(root):
    return profile.remote_visibility(root)[0]


def t9_gh_answers():
    root = repo("t9-gh", "https://github.com/octo/prefs.git")
    cases = [
        ("PRIVATE", visibility_json("PRIVATE"), 0, "private"),
        ("PUBLIC", visibility_json("PUBLIC"), 0, "public"),
        ("INTERNAL", visibility_json("INTERNAL"), 0, "unknown"),
        ("exit 1", visibility_json("PRIVATE"), 1, "unknown"),
        ("garbage", "not json at all", 0, "unknown"),
    ]
    for label, out, code, want in cases:
        fake_gh(out, code)
        got = state_of(root)
        h.test_result("T9 %s gives %s" % (label, want), got == want, repr(got))
        log = GH_LOG.read_text()
        h.test_result("T9 %s asks gh about the repo" % label,
                      "repo view github.com/octo/prefs --json visibility" in log, repr(log))


def t9_no_gh():
    root = repo("t9-no-gh", "https://github.com/octo/prefs.git")
    with_gh = os.environ["PATH"]
    os.environ["PATH"] = str(NO_GH_BIN)
    try:
        got = state_of(root)
    finally:
        os.environ["PATH"] = with_gh
    h.test_result("T9 gh missing gives unknown", got == "unknown", repr(got))


def t9_other_hosts():
    for name, url in (("gitlab", "https://gitlab.com/octo/prefs.git"),
                      ("self-hosted", "git@git.example.internal:octo/prefs.git")):
        root = repo("t9-" + name, url)
        fake_gh(visibility_json("PRIVATE"))
        got = state_of(root)
        h.test_result("T9 %s gives unknown" % name, got == "unknown", repr(got))
        h.test_result("T9 %s does not call gh" % name, GH_LOG.read_text() == "", GH_LOG.read_text())


def t9_no_origin():
    fake_gh(visibility_json("PRIVATE"))
    got = state_of(repo("t9-none"))
    h.test_result("T9 no origin gives none", got == "none", repr(got))


def profile_with_bare(name):
    """A profile repo with one commit already in a bare repo and one commit not yet pushed."""
    root = TMP / name
    root.mkdir()
    git(root, "init", "-q")
    profile.init_layout(root)
    bare = TMP / (name + "-bare.git")
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    git(root, "push", "-q", str(bare), "HEAD")
    (root / "principles.md").write_text("new private content\n")
    git(root, "commit", "-q", "-am", "unpushed")
    # Any SSH connection is served by the bare repo, so a push that slips through really lands.
    ssh = script(TMP / (name + "-ssh"), 'echo "$@" >> "%s"\nexec git receive-pack "%s"\n' % (SSH_LOG, bare))
    os.environ["GIT_SSH_COMMAND"] = str(ssh)
    os.environ["GIT_SSH_VARIANT"] = "simple"
    SSH_LOG.write_text("")
    return root, bare


def commits(bare):
    return set(git(bare, "rev-list", "--all").split())


def refused(root):
    """The ProfileRefused message, or None when push did not refuse."""
    try:
        profile.push(root)
    except profile.ProfileRefused as exc:
        return str(exc)
    return None


def t10_refused(name, url, gh_out, gh_code=0):
    root, bare = profile_with_bare("t10-" + name)
    if url == "bare":
        git(root, "remote", "add", "origin", str(bare))
    elif url:
        git(root, "remote", "add", "origin", url)
    before = commits(bare)
    fake_gh(gh_out, gh_code)
    message = refused(root)
    h.test_result("T10 %s raises ProfileRefused" % name,
                  message is not None and message.startswith("refusing to push:"), repr(message))
    if name == "public":
        h.test_result("T10 public message says is public", "is public" in (message or ""), repr(message))
    h.test_result("T10 %s pushes nothing" % name, commits(bare) == before and SSH_LOG.read_text() == "")


def t10_private():
    root, bare = profile_with_bare("t10-private")
    git(root, "remote", "add", "origin", "https://github.com/octo/fetch-only.git")
    git(root, "config", "remote.origin.pushurl", "git@github.com:octo/push-target.git")
    fake_gh(visibility_json("PRIVATE"))
    head = git(root, "rev-parse", "HEAD")
    profile.push(root)
    h.test_result("T10 private push delivers the commit", head in commits(bare))
    asked, sent = GH_LOG.read_text(), SSH_LOG.read_text()
    h.test_result("T10 visibility is checked on the push URL",
                  "octo/push-target" in asked and "octo/fetch-only" not in asked, repr(asked))
    h.test_result("T10 push goes to the push URL", "octo/push-target" in sent, repr(sent))


def t12_rewrite():
    # A rewrite rule whose prefix matches the resolved push URL would rewrite it again when git
    # receives it on the command line, so the push must be refused and nothing may land.
    for kind in ("pushInsteadOf", "insteadOf"):
        root, bare = profile_with_bare("t12-match-" + kind.lower())
        git(root, "remote", "add", "origin", "git@github.com:octo/prefs.git")
        git(root, "config", "url.git@github.com:octo/.%s" % kind, "git@github.com:octo/")
        before = commits(bare)
        fake_gh(visibility_json("PRIVATE"))
        message = refused(root)
        h.test_result("T12 matching %s raises ProfileRefused" % kind,
                      message is not None and message.startswith("refusing to push:")
                      and "url rewrite" in message, repr(message))
        h.test_result("T12 matching %s pushes nothing" % kind,
                      commits(bare) == before and SSH_LOG.read_text() == "", repr(SSH_LOG.read_text()))

    # A rule that does not match the push URL must not block a private push.
    root, bare = profile_with_bare("t12-other")
    git(root, "remote", "add", "origin", "git@github.com:octo/prefs.git")
    git(root, "config", "url.ssh://elsewhere.example/.pushInsteadOf", "https://gitlab.com/")
    fake_gh(visibility_json("PRIVATE"))
    head = git(root, "rev-parse", "HEAD")
    message = refused(root)
    h.test_result("T12 non-matching rule still pushes", message is None and head in commits(bare),
                  repr(message))


def t11():
    for url in ("https://github.com/octo/my.prefs", "https://github.com/octo/my.prefs.git",
                "git@github.com:octo/my.prefs", "git@github.com:octo/my.prefs.git",
                "ssh://git@github.com/octo/my.prefs", "ssh://git@github.com/octo/my.prefs.git"):
        got = profile.parse_github(url)
        h.test_result("T11 parses %s" % url, got == ("octo", "my.prefs"), repr(got))
    for url in ("https://gitlab.com/octo/prefs.git", "git@git.example.internal:octo/prefs.git",
                "ssh://git@bitbucket.org/octo/prefs.git", "https://github.com.example.com/octo/prefs",
                "https://example.com/github.com/octo/prefs", "/srv/git/prefs.git", "../prefs",
                "file:///srv/git/prefs.git"):
        got = profile.parse_github(url)
        h.test_result("T11 rejects %s" % url, got is None, repr(got))


CASES = [
    ("T9 gh answers", t9_gh_answers),
    ("T9 gh missing", t9_no_gh),
    ("T9 other hosts", t9_other_hosts),
    ("T9 no origin", t9_no_origin),
    ("T10 public", lambda: t10_refused("public", "git@github.com:octo/prefs.git", visibility_json("PUBLIC"))),
    ("T10 gh fails", lambda: t10_refused("gh-fails", "git@github.com:octo/prefs.git", "", 1)),
    ("T10 local remote", lambda: t10_refused("local-remote", "bare", visibility_json("PRIVATE"))),
    ("T10 no remote", lambda: t10_refused("no-remote", None, visibility_json("PRIVATE"))),
    ("T10 private", t10_private),
    ("T11", t11),
    ("T12 url rewrite", t12_rewrite),
]

for case_name, case in CASES:
    try:
        case()
    except Exception:
        h.test_result("%s ran without error" % case_name, False, traceback.format_exc())

h.summarize_and_exit()
