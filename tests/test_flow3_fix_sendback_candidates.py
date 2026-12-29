#!/usr/bin/env python3
"""
Tests for fix.sendback_candidates: it names the finding ids _fresh would take, in _fresh's order, and writes
nothing to the flow.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix  # noqa: E402


def finding(fid: str, file: str) -> Dict[str, Any]:
    return {"id": fid, "lens": "Uncle Bob", "file": file, "line": 1, "severity": "high", "title": "Title " + fid,
            "detail": "Detail", "suggestion": "Suggest", "status": "confirmed", "bucket": "doing_it"}


def review_round(number: int, base: str, findings: List[Dict[str, Any]],
                 answers: Dict[str, Any]) -> Dict[str, Any]:
    triage = {"doing_it": [{"finding_id": f["id"], "fix": "Do it", "files": [f["file"]]} for f in findings],
              "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""}
    return {"round": number, "from": base, "to": base, "findings": findings, "triage": triage,
            "measurements": [], "answers": answers}


h = Harness("flow3 fix sendback_candidates tests")

clone = TMP / "repo"
fresh_repo(TMP, TMP / "origin.git", clone,
           {".claude/flow.yaml": "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\nprotected_paths: [docs/]\n",
            "a.py": "a = 1\n", "b.py": "b = 1\n", "docs/spec.md": "spec\n"}, set_head=True)
flow = FlowDir.create("candidates", 1, "Ticket candidates", clone)
flow.set("worktree", str(clone))
flow.set("base", "main")
base = gitops.head_sha(clone)
flow.set_data("worktree", {"base_sha": base})
# A human `fix` answer and a send-back note with no items yet: both are things _fresh writes to the flow.
older = review_round(0, base, [finding("r0-1", "a.py")], {})
latest = review_round(1, base, [finding("r1-2", "b.py"), finding("r1-1", "a.py"),
                                finding("r1-3", "docs/spec.md"), finding("r1-4", "a.py")],
                      {"r1-1": {"option_id": "fix", "source": "human", "text": "yes"}})
flow.set_data("review", {"rounds": [older, latest], "phase": "done"})
flow.set_data("fix", {"rounds": [{"review_round": 1, "fixed": ["r1-4"]}]})
flow.set_data("sendback", {"notes": "- Rename the helper", "handled": False})
ctx = context.build(flow)


def check(name: str, expected: List[str]) -> None:
    before = flow.load()
    got = fix.sendback_candidates(ctx)
    after = flow.load()
    h.test_result(name + ": the ids in fix order", got == expected, str(got))
    h.test_result(name + ": the flow's stored data is unchanged", after == before, str(after.get("data")))
    taken = [i for i, item in fix._fresh(ctx)["items"].items() if not item.get("sendback")]
    h.test_result(name + ": the same as _fresh takes", got == taken, "got=%s fresh=%s" % (got, taken))


# fixed (r1-4) and protected (r1-3) findings are not taken, nor is the send-back point
check("latest round", ["r1-2", "r1-1"])

flow.set_data("finish", {"model": "opus"})
check("finish with a model takes every round", ["r1-2", "r1-1", "r0-1"])

flow.set_data("fix", {"rounds": [{"review_round": 1, "fixed": ["r0-1", "r1-1", "r1-2", "r1-4"]}]})
flow.set_data("mustdo", {})
flow.set_data("sendback", {"notes": "- Rename the helper", "handled": False})
check("only a send-back point left", [])

h.summarize_and_exit()
