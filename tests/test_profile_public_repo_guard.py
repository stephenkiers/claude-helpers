#!/usr/bin/env python3
"""Guard: no private profile data (principles, evidence, project files) is tracked in this public repo."""

import subprocess
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

h = Harness("Profile data stays out of the public repo")

listing = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, text=True, check=True)
tracked = [PurePosixPath(name) for name in listing.stdout.split("\0") if name]

# Without this, an empty listing would make every check below pass.
h.test_result("git ls-files lists this repo", PurePosixPath("install.sh") in tracked)

for name in ("principles.md", "VERSION", "sources.yaml"):
    h.test_result("no root %s" % name, PurePosixPath(name) not in tracked)

evidence = [str(p) for p in tracked if "evidence" in p.parts[:-1]]
h.test_result("no path under an evidence/ directory", not evidence, repr(evidence))

projects = [str(p) for p in tracked if len(p.parts) == 2 and p.parts[0] == "projects" and p.suffix == ".md"]
h.test_result("no projects/*.md", not projects, repr(projects))

h.summarize_and_exit()
