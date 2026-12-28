#!/usr/bin/env python3
"""T10: a review follow-up (`file_start`) is only queued for Tower, during a shutdown and without one (#1290)."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-shutdown-followup-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import shutdown, tickets  # noqa: E402
from scripts.flow3.steps import review  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

h = Harness("flow3 review follow-up during shutdown")

review._save = lambda flow, cur, phase: None  # type: ignore[assignment]
review.record.journal = lambda flow, line: None  # type: ignore[assignment]


class _Ctx:
    repo, issue = "demo", 7
    repo_root = TMP
    flow = type("F", (), {"path": TMP, "get": lambda self, key: None, "data": lambda self, name: {}})()
    provider = None  # an issue already on record is not filed or looked up again


def file_start(fid, number):
    """Answer `file_start` on a finding outside this ticket; returns the deferral's reason."""
    cur = {"filed": {fid: {"issue": number, "title": "Follow up " + fid}}}
    triage = {"needs_you": [{"finding_id": fid, "deferral": {"scope": "beyond"}}], "doing_it": [], "deferred": []}
    finding = {"id": fid, "title": "t", "file": "a.py", "severity": "MEDIUM", "fix": "do it"}
    review._apply_answers(_Ctx(), cur, triage, {fid: Answer(fid, "file_start", "Start it", "human")}, {fid: finding})
    return triage["deferred"][0]["reason"]


shutdown.begin([])
reason = file_start("f1", 11)
rows = {r["issue"]: r["state"] for r in tickets.load("demo")}
h.test_result("while draining, the follow-up is queued for Tower and nothing is launched", rows == {11: "queued"}
              and not hasattr(review, "detach"), repr(rows))
h.test_result("while draining, the reason does not claim it is starting", "is starting now" not in reason, reason)
h.test_result("the reason says it is queued", "#11" in reason and "queued" in reason, reason)

shutdown.clear()
file_start("f2", 12)
rows = {r["issue"]: r["state"] for r in tickets.load("demo")}
h.test_result("with no shutdown, a follow-up is queued the same way", rows == {11: "queued", 12: "queued"}, repr(rows))

h.summarize_and_exit()
