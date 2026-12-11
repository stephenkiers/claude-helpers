#!/usr/bin/env python3
"""Tests for scripts/flow3/profile.py: the profile repo layout, its prefs key, and key validation."""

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
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
for who in ("AUTHOR", "COMMITTER"):
    os.environ["GIT_%s_NAME" % who] = "t"
    os.environ["GIT_%s_EMAIL" % who] = "t@example.invalid"
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import principles, profile  # noqa: E402

h = Harness("Flow v3 profile layout")


def git(root, *args):
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True).stdout.strip()


def raises_profile_error(fn):
    try:
        fn()
    except profile.ProfileError:
        return True
    except Exception as exc:  # a different error is a failure, not a crash of the suite
        print("  unexpected %r" % exc)
    return False


def snapshot(root):
    files = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*")
             if p.is_file() and ".git" not in p.relative_to(root).parts}
    return files, git(root, "rev-parse", "HEAD")


def new_root(name):
    root = TMP / name
    root.mkdir()
    profile.init_layout(root)
    return root


# T1: layout and version
root = new_root("layout")
h.test_result("init: git repo", (root / ".git").is_dir())
h.test_result("init: files", all((root / n).is_file() for n in ("principles.md", "VERSION", "sources.yaml")))
h.test_result("init: dirs", (root / "projects").is_dir() and (root / "evidence").is_dir())
h.test_result("init: VERSION content", (root / "VERSION").read_text() == "1\n")
h.test_result("init: exactly one commit", git(root, "rev-list", "--count", "HEAD") == "1")
tracked = git(root, "ls-files").splitlines()
h.test_result("init: files committed", {"principles.md", "VERSION", "sources.yaml"} <= set(tracked), repr(tracked))
h.test_result("init: tree is clean", git(root, "status", "--porcelain") == "")
h.test_result("read_version is 1", profile.read_version(root) == 1)

PRINCIPLE = principles.Principle(id="P-small-steps", title="Small steps", statement="Ship small changes.",
                                 spirit="Easy to review.", revisit_if="Overhead dominates.", scope="personal")

for label, content in (("two", "2\n"), ("abc", "abc\n"), ("missing", None)):
    bad = new_root("version-" + label)
    if content is None:
        (bad / "VERSION").unlink()
    else:
        (bad / "VERSION").write_text(content)
    h.test_result("read_version rejects %s" % label, raises_profile_error(lambda: profile.read_version(bad)))
    before = snapshot(bad)
    h.test_result("add_principle rejects %s VERSION" % label, raises_profile_error(
        lambda: profile.add_principle(bad, PRINCIPLE, "personal", "owner.name")))
    h.test_result("add_principle writes nothing with %s VERSION" % label, snapshot(bad) == before)

# T2: the prefs key
prefs = TMP / "preferences.yaml"
OTHER = ["# my preferences", "editor: vim", "", "# trailing note", "theme: dark"]
prefs.write_text("\n".join(OTHER) + "\n")
h.test_result("prefs: missing key is None", profile.profile_path(prefs) is None)


def other_lines():
    return [line for line in prefs.read_text().splitlines() if not line.startswith("profile_repo:")]


first = TMP / "first-profile"
profile.set_profile_path(first, prefs)
h.test_result("prefs: round trip", profile.profile_path(prefs) == first)
h.test_result("prefs: key line written", "profile_repo: %s" % first in prefs.read_text().splitlines())
h.test_result("prefs: other lines unchanged", other_lines() == OTHER, repr(other_lines()))

second = TMP / "second-profile"
profile.set_profile_path(second, prefs)
h.test_result("prefs: replaced", profile.profile_path(prefs) == second)
h.test_result("prefs: one key line", sum(line.startswith("profile_repo:")
                                         for line in prefs.read_text().splitlines()) == 1)
h.test_result("prefs: other lines still unchanged", other_lines() == OTHER, repr(other_lines()))

before_text = prefs.read_text()
h.test_result("prefs: relative path rejected", raises_profile_error(
    lambda: profile.set_profile_path(Path("relative/profile"), prefs)))
h.test_result("prefs: rejected path leaves file alone", prefs.read_text() == before_text)

h.test_result("prefs: missing file is None", profile.profile_path(TMP / "no-such.yaml") is None)
empty = TMP / "empty.yaml"
empty.write_text("editor: vim\nprofile_repo:\n")
h.test_result("prefs: empty value is None", profile.profile_path(empty) is None)

# T3: key validation
for key in ("", "..", "a/b", ".hidden", "-x", "a\\b"):
    h.test_result("validate_key rejects %r" % key, raises_profile_error(lambda: profile.validate_key(key)))
for key in ("owner.name", "my-repo_1"):
    try:
        got = profile.validate_key(key)
    except profile.ProfileError as exc:
        got = exc
    h.test_result("validate_key accepts %r" % key, got == key, repr(got))

h.summarize_and_exit()
