#!/usr/bin/env python3
"""
Tests for the merge gate's send-back block (scripts/flow3/mergegate.py): which open findings the next send-back
fix round takes, which it does not, and the exact command.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-mgsendback-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, mergegate  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix  # noqa: E402

COMMAND = 'Send back with: python3 -m scripts.flow3 merge 1 --repo sendback --send-back "NOTES"'


def finding(fid: str, file: str) -> Dict[str, Any]:
    return {"id": fid, "lens": "Uncle Bob", "file": file, "line": 1, "severity": "high", "title": "Title " + fid,
            "detail": "Detail", "suggestion": "Suggest", "status": "confirmed", "bucket": "doing_it"}


def review_round(number: int, base: str, findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    triage = {"doing_it": [{"finding_id": f["id"], "fix": "Do it", "files": [f["file"]]} for f in findings],
              "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""}
    return {"round": number, "from": base, "to": base, "findings": findings, "triage": triage,
            "measurements": [], "answers": {}}


def listed(text: str) -> Tuple[Set[str], Set[str]]:
    """
    (ids listed as taken, ids listed as not taken). An id counts when it is on a line that says so, or under
    such a heading up to the next blank line or other heading.
    """
    taken: Set[str] = set()
    left: Set[str] = set()
    into: Optional[Set[str]] = None
    for line in text.splitlines():
        low = line.lower()
        if re.search(r"\bnot\b[^:]*\btake[sn]?\b", low):
            into = left
        elif re.search(r"\btake[sn]?\b", low):
            into = taken
        elif not low.strip() or low.rstrip().endswith(":") or "send back with" in low:
            into = None
        if into is not None:
            into.update(re.findall(r"\br\d+-\d+\b", line))
    return taken, left


h = Harness("flow3 mergegate send-back")

clone = TMP / "repo"
fresh_repo(TMP, TMP / "origin.git", clone,
           {".claude/flow.yaml": "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\nprotected_paths: [docs/]\n",
            "a.py": "a = 1\n", "b.py": "b = 1\n", "docs/spec.md": "spec\n"}, set_head=True)
flow = FlowDir.create("sendback", 1, "Send-back list", clone)
flow.set("worktree", str(clone))
flow.set("base", "main")
base = gitops.head_sha(clone)
flow.set_data("worktree", {"base_sha": base})
# Open: r0-1 (an older round), r1-1, r1-2, and r1-3 (in a protected file). r1-4 is fixed.
flow.set_data("review", {"phase": "done", "rounds": [
    review_round(0, base, [finding("r0-1", "a.py")]),
    review_round(1, base, [finding("r1-2", "b.py"), finding("r1-1", "a.py"),
                           finding("r1-3", "docs/spec.md"), finding("r1-4", "a.py")])]})
flow.set_data("fix", {"rounds": [{"review_round": 1, "fixed": ["r1-4"]}]})
ctx = context.build(flow)


def check(name: str, taken: Set[str], left: Set[str]) -> None:
    text = mergegate.screen(ctx)
    got_taken, got_left = listed(text)
    h.test_result(name + ": the findings listed as taken", got_taken == taken, "%s\n%s" % (got_taken, text))
    h.test_result(name + ": the other open findings are listed as not taken", got_left == left,
                  "%s\n%s" % (got_left, text))
    h.test_result(name + ": shows the exact command", COMMAND in text, text)


check("latest round", {"r1-1", "r1-2"}, {"r0-1", "r1-3"})

# "Finish with <model>" makes the next fix round take every review round: the gate must follow the selection.
flow.set_data("finish", {"model": "opus"})
check("finish with a model", {"r0-1", "r1-1", "r1-2"}, {"r1-3"})


def broken(*_args: Any, **_kwargs: Any) -> List[str]:
    raise RuntimeError("the fix selection cannot be worked out")


real = fix.sendback_candidates
fix.sendback_candidates = broken
try:
    text, error = mergegate.screen(ctx), ""
except Exception as exc:  # the failure under test: the gate must not raise
    text, error = "", repr(exc)
finally:
    fix.sendback_candidates = real
h.test_result("selection fails: the gate still renders", "MERGE GATE  #1" in text and "Cost:" in text, error or text)
h.test_result("selection fails: the gate still shows the command", COMMAND in text, error or text)

h.summarize_and_exit()
