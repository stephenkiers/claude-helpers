#!/usr/bin/env python3
"""Tests for the `python3 -m scripts.flow3 profile ...` commands.

No network: `gh` is a fake script on PATH.
"""

import os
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
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["GIT_TERMINAL_PROMPT"] = "0"
os.environ["GIT_CEILING_DIRECTORIES"] = str(TMP)
os.environ["PYTHONPATH"] = str(ROOT)
for _who in ("AUTHOR", "COMMITTER"):
    os.environ["GIT_%s_NAME" % _who] = "Test"
    os.environ["GIT_%s_EMAIL" % _who] = "test@example.com"

from _test_harness import Harness  # noqa: E402

h = Harness("Flow v3 profile CLI")

GH = TMP / "bin" / "gh"
GH.parent.mkdir()
GH.write_text('#!/bin/sh\nprintf \'{"visibility":"%s"}\\n\' "${FAKE_GH_VISIBILITY:-PRIVATE}"\n')
GH.chmod(0o755)
os.environ["PATH"] = str(GH.parent) + os.pathsep + os.environ["PATH"]


def git(root, *args):
    return subprocess.run(["git", "-C", str(root)] + list(args), check=True,
                          capture_output=True, text=True).stdout.strip()


def sandbox(name):
    """Fresh HOME and config home; returns the case's directory."""
    base = TMP / name
    (base / "userhome" / ".claude").mkdir(parents=True)
    (base / "config").mkdir()
    os.environ["HOME"] = str(base / "userhome")
    os.environ["FLOW3_CONFIG_HOME"] = str(base / "config")
    return base


def cli(cwd, *args):
    return subprocess.run([sys.executable, "-m", "scripts.flow3", "profile"] + list(args),
                          cwd=str(cwd), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=60)


def output(done):
    return "exit %s\n%s%s" % (done.returncode, done.stdout, done.stderr)


def seeded_profile(base):
    """A committed profile repo with the version 1 layout and no remote."""
    root = base / "profile"
    for d in ("projects", "evidence"):
        (root / d).mkdir(parents=True)
        (root / d / ".gitkeep").write_text("")
    (root / "VERSION").write_text("1\n")
    (root / "principles.md").write_text("")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "seed")
    return root


def recorded_prefs():
    path = Path(os.environ["HOME"]) / ".claude" / "preferences.yaml"
    return path.read_text() if path.exists() else ""


def links():
    """The personal link and any project links that exist."""
    personal = Path(os.environ["HOME"]) / ".claude" / "principles.md"
    found = [personal] if os.path.lexists(str(personal)) else []
    return found + list(Path(os.environ["FLOW3_CONFIG_HOME"]).glob("*.principles.md"))


def add_args():
    return ["add", "--id", "P-x", "--title", "Keep it small",
            "--statement", "Prefer the narrowest change.",
            "--spirit", "Small changes are easy to review.",
            "--revisit-if", "The ticket needs more.",
            "--quote", "please keep the change as small as you can", "--session", "s1"]


def t21_skip():
    base = sandbox("t21-skip")
    done = cli(base, "setup", "--skip")
    h.test_result("T21 setup --skip exits 0", done.returncode == 0, output(done))
    h.test_result("T21 setup --skip writes no prefs key", "profile_repo" not in recorded_prefs(),
                  recorded_prefs())
    h.test_result("T21 setup --skip creates no link", links() == [], repr(links()))


def t21_create():
    base = sandbox("t21-create")
    root = base / "profile"
    done = cli(base, "setup", "--path", str(root), "--create")
    h.test_result("T21 setup --create exits 0", done.returncode == 0, output(done))
    version = root / "VERSION"
    h.test_result("T21 setup --create writes the layout",
                  version.is_file() and version.read_text() == "1\n"
                  and (root / "principles.md").is_file()
                  and (root / "projects").is_dir() and (root / "evidence").is_dir())
    h.test_result("T21 setup --create records profile_repo",
                  "profile_repo: %s" % root in recorded_prefs(), recorded_prefs())
    personal = Path.home() / ".claude" / "principles.md"
    h.test_result("T21 setup --create links the personal principles",
                  personal.is_symlink() and personal.resolve() == (root / "principles.md").resolve())


def t21_public():
    base = sandbox("t21-public")
    root = seeded_profile(base)
    git(root, "remote", "add", "origin", "https://github.com/octo/prefs.git")
    os.environ["FAKE_GH_VISIBILITY"] = "PUBLIC"
    try:
        done = cli(base, "setup", "--path", str(root))
    finally:
        del os.environ["FAKE_GH_VISIBILITY"]
    h.test_result("T21 setup on a public profile exits 1", done.returncode == 1, output(done))
    h.test_result("T21 setup on a public profile records nothing",
                  "profile_repo" not in recorded_prefs(), recorded_prefs())
    h.test_result("T21 setup on a public profile creates no link", links() == [], repr(links()))


def configured_profile(base):
    root = seeded_profile(base)
    done = cli(base, "setup", "--path", str(root))
    h.test_result("%s setup of the profile succeeds" % base.name, done.returncode == 0, output(done))
    return root


def t21_push_no_remote():
    base = sandbox("t21-push")
    configured_profile(base)
    done = cli(base, "push")
    h.test_result("T21 push with no remote exits 1", done.returncode == 1, output(done))
    h.test_result("T21 push with no remote says refusing to push",
                  "refusing to push" in done.stderr, output(done))


def t22_key_from_cwd():
    base = sandbox("t22")
    root = configured_profile(base)
    source = base / "source"
    source.mkdir()
    git(source, "init", "-q")
    git(source, "remote", "add", "origin", "https://github.com/o/n.git")

    done = cli(source, "mode", "exclude")
    h.test_result("T22 mode without --key exits 0", done.returncode == 0, output(done))
    sources = root / "sources.yaml"
    recorded = sources.read_text() if sources.is_file() else ""
    h.test_result("T22 mode is recorded for o.n", "o.n: exclude" in recorded, repr(recorded))

    head = git(root, "rev-parse", "HEAD")
    evidence = sorted(p.name for p in (root / "evidence").iterdir())
    done = cli(source, *add_args())
    h.test_result("T22 add without --key exits 0", done.returncode == 0, output(done))
    h.test_result("T22 add prints excluded", "excluded" in done.stdout, output(done))
    h.test_result("T22 profile HEAD is unchanged", git(root, "rev-parse", "HEAD") == head)
    h.test_result("T22 no project file", not (root / "projects" / "o.n.md").exists())
    h.test_result("T22 no new evidence file",
                  sorted(p.name for p in (root / "evidence").iterdir()) == evidence)
    link = Path(os.environ["FLOW3_CONFIG_HOME"]) / "o.n.principles.md"
    h.test_result("T22 no o.n link", not os.path.lexists(str(link)))


def t22_outside_git():
    base = sandbox("t22-plain")
    configured_profile(base)
    plain = base / "plain"
    plain.mkdir()
    done = cli(plain, *add_args())
    h.test_result("T22 add outside a git repo exits 1", done.returncode == 1, output(done))
    h.test_result("T22 add outside a git repo says needs --key",
                  "needs --key" in done.stderr, output(done))


def t22_no_origin():
    base = sandbox("t22-no-origin")
    root = configured_profile(base)
    source = base / "source"
    source.mkdir()
    git(source, "init", "-q")

    head = git(root, "rev-parse", "HEAD")
    done = cli(source, "mode", "exclude")
    h.test_result("T22 mode without origin exits 1", done.returncode == 1, output(done))
    h.test_result("T22 mode without origin says needs --key",
                  "--key" in done.stderr, output(done))
    h.test_result("T22 mode without origin records nothing",
                  not (root / "sources.yaml").exists())
    h.test_result("T22 mode without origin commits nothing",
                  git(root, "rev-parse", "HEAD") == head)

    done = cli(source, *add_args())
    h.test_result("T22 add without origin exits 1", done.returncode == 1, output(done))
    h.test_result("T22 add without origin says needs --key",
                  "--key" in done.stderr, output(done))
    h.test_result("T22 add without origin commits nothing",
                  git(root, "rev-parse", "HEAD") == head)
    h.test_result("T22 add without origin writes no project file",
                  not (root / "projects" / "o.n.md").exists())


CASES = [
    ("T21 skip", t21_skip),
    ("T21 create", t21_create),
    ("T21 public", t21_public),
    ("T21 push no remote", t21_push_no_remote),
    ("T22 key from cwd", t22_key_from_cwd),
    ("T22 outside git", t22_outside_git),
    ("T22 no origin", t22_no_origin),
]

for case_name, case in CASES:
    try:
        case()
    except Exception:
        h.test_result("%s ran without error" % case_name, False, traceback.format_exc())

h.summarize_and_exit()
