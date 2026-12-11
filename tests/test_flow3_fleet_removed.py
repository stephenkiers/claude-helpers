#!/usr/bin/env python3
"""#787: flow3's fleet layer is gone, and /expert-fleet and scripts/fleet.py are deprecated for Tower."""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-fleet-removed-")).resolve()
(TMP / "userhome").mkdir()
ENV = dict(os.environ, FLOW3_HOME=str(TMP / "home"), HOME=str(TMP / "userhome"), PYTHONDONTWRITEBYTECODE="1")
ENV.pop("FLOW3_CONFIG_HOME", None)

from _test_harness import Harness  # noqa: E402

h = Harness("flow3 fleet removed (#787)")


def read(rel):
    path = ROOT / rel
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def stray_fleet_lines(rel, also_allowed=()):
    """
    Lines naming "fleet" that are not deprecation notes. A deprecation note is a line that says "deprecat",
    or sits directly next to one that does (a wrapped note). `also_allowed` strings are removed first.
    """
    lines = read(rel).splitlines()
    out = []
    for i, line in enumerate(lines):
        for ok in also_allowed:
            line = line.replace(ok, "")
        near = " ".join(lines[max(0, i - 1):i + 2]).lower()
        if "fleet" in line.lower() and "deprecat" not in near:
            out.append("%s:%d: %s" % (rel, i + 1, lines[i].strip()[:100]))
    return out


def summary(found):
    return "%d line(s): %s" % (len(found), " | ".join(found[:5]))


def flow3(*args):
    return subprocess.run([sys.executable, "-m", "scripts.flow3"] + list(args), cwd=str(ROOT), env=ENV,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)


# -- no fleet left in the flow3 source ---------------------------------------------------------
sources = sorted(p for p in (ROOT / "scripts" / "flow3").rglob("*")
                 if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc")
stray = [x for p in sources for x in stray_fleet_lines(str(p.relative_to(ROOT)))]
h.test_result("scripts/flow3 sources were found", bool(sources), str(len(sources)))
h.test_result("scripts/flow3 names fleet only in deprecation notes", not stray, summary(stray))

# -- deleted files ------------------------------------------------------------------------------
for rel in ("scripts/flow3/fleet.py", "scripts/flow3/epic_board.py", "docs/v3/EPIC.md",
            "tests/test_flow3_fleet.py"):
    h.test_result("%s is deleted" % rel, not (ROOT / rel).exists())

# -- the CLI ------------------------------------------------------------------------------------
for args in (("fleet",), ("fleet", "status"), ("fleet", "board")):
    res = flow3(*args)
    said = (res.stdout + res.stderr).lower()
    h.test_result("`flow3 %s` is rejected as no longer a command" % " ".join(args),
                  res.returncode != 0 and any(w in said for w in ("invalid choice", "deprecat", "removed", "unknown")),
                  "rc=%d out=%r" % (res.returncode, said[-300:]))

modules = sorted(".".join(p.relative_to(ROOT).with_suffix("").parts) for p in sources
                 if p.suffix == ".py" and p.name not in ("__main__.py", "__init__.py"))
res = subprocess.run([sys.executable, "-c", "import importlib, sys\nfor m in sys.argv[1:]: importlib.import_module(m)",
                      "scripts.flow3"] + modules, cwd=str(ROOT), env=ENV, stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
h.test_result("every scripts.flow3 module still imports", res.returncode == 0, res.stderr[-500:])

for sub in ("rule", "sweep"):
    res = flow3("epic", sub, "--help")
    h.test_result("`flow3 epic %s` still exists" % sub, res.returncode == 0,
                  "rc=%d err=%r" % (res.returncode, res.stderr[-300:]))
    # Running it for a missing epic must reach the command's own refusal, not crash on a removed import.
    res = flow3("epic", sub, "o/r", "1", *(["text"] if sub == "rule" else []))
    h.test_result("`flow3 epic %s` runs and refuses an unknown epic" % sub,
                  res.returncode == 1 and "not a live epic ticket" in res.stderr,
                  "rc=%d err=%r" % (res.returncode, res.stderr[-300:]))

# -- deprecation of v1's fleet ------------------------------------------------------------------
doc = read("commands/expert-fleet.md")
h.test_result("commands/expert-fleet.md says it is deprecated", "deprecat" in doc.lower())
h.test_result("commands/expert-fleet.md names Tower", re.search(r"\bTower\b", doc) is not None)
script = read("scripts/fleet.py")
h.test_result("scripts/fleet.py still exists", bool(script))
h.test_result("scripts/fleet.py says it is deprecated", "deprecat" in script.lower())
h.test_result("scripts/fleet.py points to Tower", re.search(r"\bTower\b", script) is not None)

# -- docs ---------------------------------------------------------------------------------------
tower = " ".join(read("docs/tower/USING.md").split())
h.test_result("docs/tower/USING.md exists", bool(tower))
h.test_result("USING.md no longer says Tower sits beside the fleet",
              not re.search(r"sits beside flow3's fleet", tower, re.I))
left = [p for p in ("fleet start", "unfinished flow3 fleet", "until the fleet is removed", "docs/v3/EPIC.md")
        if p in tower]
h.test_result("USING.md does not describe the flow3 fleet as live", not left, repr(left))

# v1's /expert-fleet and its runner may still be named in these two.
V1 = ("/expert-fleet", "expert-fleet", "scripts/fleet.py")
for rel in ("commands/flow3.md", "docs/v3/USING.md", "docs/v3/PLAN.md"):
    found = stray_fleet_lines(rel, V1)
    h.test_result("%s has no fleet text" % rel, bool(read(rel)) and not found, summary(found))
h.test_result("commands/flow3.md has no `/flow3 watch`",
              not re.search(r"/flow3 watch|^#+.*\bwatch\b|^\s*[-*|]\s*`watch\b", read("commands/flow3.md"), re.M | re.I))

# CLAUDE.md keeps the v1 fleet (ADR-0025) text, so only flow3's fleet phrases are checked.
claude = read("CLAUDE.md")
left = [p for p in ("fleet board", "/flow3 watch", "docs/v3/EPIC.md", "or a fleet, from issue",
                    "A fleet is run as one epic") if p in claude]
h.test_result("CLAUDE.md has no flow3 fleet text", not left, repr(left))

h.summarize_and_exit()
