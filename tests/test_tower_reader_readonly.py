#!/usr/bin/env python3
"""
Tower's reader writes nothing under FLOW3_HOME, and uses only the public names of flow3's inbox.
"""
import json
import os
import stat
import sys
from pathlib import Path
from typing import Dict, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-reader-ro-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import inbox  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import reader  # noqa: E402

FLOW3 = TMP / "flow3"
OLD = 1_000_000_000  # 2001: any rewrite shows up as a changed mtime


def make_flow(issue: int, title: str, stage: str, status: str) -> FlowDir:
    flow = FlowDir.create("alpha", issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    flow.event("start", note="fake")
    return flow


def tree(root: Path) -> Dict[str, Tuple[int, int, int]]:
    """root and every path under it -> (file type, size, mtime_ns)."""
    out: Dict[str, Tuple[int, int, int]] = {}
    for p in [root] + list(root.rglob("*")):
        st = p.lstat()
        out[str(p)] = (stat.S_IFMT(st.st_mode), st.st_size, st.st_mtime_ns)
    return out


h = Harness("Tower reader read-only")

# ---- T3: no writes ------------------------------------------------------------------------------
running = make_flow(1, "Running", "implement", "running")
waiting = make_flow(2, "Waiting", "plan", "waiting_human")
(waiting.path / "questions.json").write_text(json.dumps({
    "stage": "plan", "created": "2026-01-01T00:00:00+00:00", "status": "open",
    "cards": [{"id": "q1", "status": "open", "question": "Which way?",
               "options": [{"id": "a", "label": "Option A"}, {"id": "b", "label": "Option B"}]}]}))
gate = make_flow(3, "Gate", "merge_gate", "merge_gate")
stopped = make_flow(4, "Stopped", "fix", "stopped")
(stopped.path / "stop.json").write_text(json.dumps({
    "cls": "check", "reason": "lint failed", "stage": "fix", "evidence": "ruff output",
    "tried": [], "resume_command": "python3 -m scripts.flow3 resume 4"}))
(FLOW3 / "empty").mkdir()
flows = [running, waiting, gate, stopped]

h.test_result("the running flow starts with no .run.lock", not (running.path / ".run.lock").exists())

for path in [FLOW3] + list(FLOW3.rglob("*")):
    os.utime(str(path), (OLD, OLD), follow_symlinks=False)
before = tree(FLOW3)

listed = reader.repos()
snap = reader.snapshot("alpha")
empty = reader.snapshot("empty")
ghost = reader.snapshot("nosuchrepo")
details = [reader.flow_detail("alpha", f.name) for f in flows]

after = tree(FLOW3)
differing = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
h.test_result("reading changes no path, type, size or mtime under FLOW3_HOME", not differing, repr(differing))

# the reads above really did read something
h.test_result("repos() lists the repos", listed == ["alpha", "empty"], repr(listed))
h.test_result("snapshot reads all four flows and their items",
              sorted(r["name"] for r in snap["flows"]) == sorted(f.name for f in flows)
              and [len(snap[k]) for k in ("questions", "merge_gates", "stops")] == [1, 1, 1], repr(snap))
h.test_result("empty and missing repos have no flows", empty["flows"] == [] and ghost["flows"] == [])
h.test_result("flow_detail reads each flow", [d["name"] for d in details] == [f.name for f in flows])

# negative control: the writing probe is visible to this comparison
inbox.is_running(running)
lock = str(running.path / ".run.lock")
h.test_result("control: inbox.is_running does create .run.lock", lock not in after and lock in tree(FLOW3))

# ---- T8: guard ----------------------------------------------------------------------------------
source = (ROOT / "scripts" / "tower" / "reader.py").read_text(encoding="utf-8")
h.test_result("reader.py contains no 'inbox._'", "inbox._" not in source)
for public in ("parse_ts", "last_ts"):
    h.test_result("inbox has %s" % public, callable(getattr(inbox, public, None)))
for private in ("_parse", "_last_ts"):
    h.test_result("inbox has no %s" % private, not hasattr(inbox, private))

h.summarize_and_exit()
