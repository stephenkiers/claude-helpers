#!/usr/bin/env python3
"""T13: a flow stopped with cls 'held' is not a Needs You item and is not counted (fake snapshots only)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-needs-hold-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import needs  # noqa: E402

h = Harness("Tower needs-you ignores held stops")

NOW = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)
SINCE = (NOW - timedelta(hours=1)).isoformat()


def stop(issue, cls):
    return {"flow": "%d-x-abc" % issue, "repo": "alpha", "issue": issue, "title": "T%d" % issue,
            "stage": "implement", "since": SINCE, "cls": cls, "reason": "r", "evidence": None,
            "resume_command": ""}


def snap(stops):
    return {"repo": "alpha", "flows": [], "questions": [], "merge_gates": [], "stops": stops}


def issues(items):
    return sorted(e["issue"] for e in items)


res = needs.queue({"alpha": snap([stop(1, "held"), stop(2, "check")])}, {}, {}, NOW, top=10, with_entries=True)
h.test_result("a held stop is not in top", issues(res["top"]) == [2], str(res))
h.test_result("a held stop is not in entries", issues(res["entries"]) == [2], str(res))

# counted nowhere: with top=0 everything real lands in rest, and the held stop must not
res = needs.queue({"alpha": snap([stop(1, "held"), stop(2, "check"), stop(3, "held")])}, {}, {}, NOW, top=0)
h.test_result("a held stop is not counted in rest", res["rest"] == {"alpha": {"problem": 1}}, str(res))

res = needs.queue({"alpha": snap([stop(1, "held")])}, {}, {}, NOW, with_entries=True)
h.test_result("only held stops leaves nothing needing the human",
              res["top"] == [] and res["rest"] == {} and res["entries"] == [], str(res))

h.summarize_and_exit()
