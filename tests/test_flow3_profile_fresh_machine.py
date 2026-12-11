#!/usr/bin/env python3
"""End to end: a fresh machine clones a profile repo, runs `profile setup`, and flows see its principles.

No network: the profile is cloned from a local path.
"""

import os
import subprocess
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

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
for _who in ("AUTHOR", "COMMITTER"):
    os.environ["GIT_%s_NAME" % _who] = "Test"
    os.environ["GIT_%s_EMAIL" % _who] = "test@example.com"
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import principles  # noqa: E402

h = Harness("Flow v3 profile fresh machine")


def git(root, *args):
    return subprocess.run(["git", "-C", str(root)] + list(args), check=True,
                          capture_output=True, text=True).stdout.strip()


def principles_text(pid, scope):
    return principles.as_text("", [principles.Principle(
        pid, "Title", "Statement.", "Spirit.", "Never.", scope)])


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def seeded_clone():
    """A committed profile repo (P-a personal, P-b for o.n), cloned as a new machine would."""
    seed, clone = TMP / "seed", TMP / "profile"
    write(seed / "VERSION", "1\n")
    write(seed / "principles.md", principles_text("P-a", "personal"))
    write(seed / "projects" / "o.n.md", principles_text("P-b", "project"))
    write(seed / "evidence" / ".gitkeep", "")
    git(seed, "init", "-q")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "seed")
    subprocess.run(["git", "clone", "-q", str(seed), str(clone)], check=True, capture_output=True)
    return clone


def source_repo():
    source = TMP / "source"
    source.mkdir()
    git(source, "init", "-q")
    git(source, "remote", "add", "origin", "https://github.com/o/n.git")
    return source


def loaded_ids(source):
    ctx = SimpleNamespace(repo_root=source, cfg=SimpleNamespace(principles="docs/principles.md"))
    return sorted(p.id for p in principles.load_for(ctx)[1])


def t20():
    clone, source = seeded_clone(), source_repo()
    done = subprocess.run([sys.executable, "-m", "scripts.flow3", "profile", "setup", "--path", str(clone)],
                          cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    h.test_result("T20 setup succeeds with an unknown-visibility origin", done.returncode == 0,
                  done.stdout + done.stderr)
    ids = loaded_ids(source)
    h.test_result("T20 load_for returns personal and project principles", ids == ["P-a", "P-b"], repr(ids))

    write(source / "docs" / "principles.md", principles_text("P-c", "project"))
    ids = loaded_ids(source)
    h.test_result("T20 the repo's own principles file replaces the profile's project file",
                  ids == ["P-a", "P-c"], repr(ids))


try:
    t20()
except Exception:
    h.test_result("T20 ran without error", False, traceback.format_exc())

h.summarize_and_exit()
