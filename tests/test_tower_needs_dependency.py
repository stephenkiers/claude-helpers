#!/usr/bin/env python3
"""#1397: a dependency stop waits on another ticket, not on you.

It goes to the ``waiting`` group, naming the ticket that would unblock it (``group_why`` and ``waiting_on``):
not a waiting item, not in top/rest/entries, not counted. Other stops stay in ``needs``; a closed issue still
wins (``finished``).
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-needs-dependency-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import needs  # noqa: E402

h = Harness("Tower Needs you: dependency stops wait (#1397)")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def stop(issue, cls, reason):
    return {"flow": "%d-x-abc" % issue, "repo": "alpha", "issue": issue, "title": "T%d" % issue,
            "stage": "worktree", "since": "2026-12-01T11:00:00+00:00", "cls": cls, "reason": reason}


def snap(stops, states=None):
    out = {"repo": "alpha", "flows": [{"name": s["flow"], "issue": s["issue"], "held_by": []} for s in stops],
           "questions": [], "merge_gates": [], "stops": list(stops)}
    if states is not None:
        out["issue_states"] = states
    return out


dep = stop(5, "dependency", "issue #5 depends on #4, which is not merged yet (state: open)")
other = stop(6, "check", "the check failed")
vague = stop(7, "dependency", "a dependency is not ready")
s = snap([dep, other, vague])
out = needs.queue({"alpha": s}, {}, {}, NOW, top=3, with_entries=True)
waiting = {e["issue"]: e for e in out["waiting"]}
h.test_result("a dependency stop is in the waiting group, not in needs",
              sorted(waiting) == [5, 7] and [e["issue"] for e in out["entries"]] == [6], str(out))
h.test_result("it names the ticket that would unblock it",
              waiting[5]["waiting_on"] == 4 and "#4" in waiting[5]["group_why"] and waiting[5]["group"] == "waiting",
              str(waiting[5]))
h.test_result("one whose reason names no ticket still waits, in plain words",
              waiting[7]["waiting_on"] is None and "another ticket" in waiting[7]["group_why"], str(waiting[7]))
h.test_result("waiting entries are not counted in rest or top",
              all(e["issue"] == 6 for e in out["top"]) and out["rest"] == {}, str(out["top"]))
h.test_result("waiting_items and waiting_issues leave it out",
              [i["issue"] for _k, i, _r in needs.waiting_items(s)] == [6] and needs.waiting_issues(s) == {6: "problem"})
h.test_result("a waiting dependency stop can be put away, with the put-away fields",
              waiting[5]["put_away"]["can"] is True
              and {"can", "why", "command", "drops", "merged_command"} <= set(waiting[5]["put_away"]),
              str(waiting[5]["put_away"]))
q = dict(stop(9, "question", "a question"), cards=[{"id": "q1", "status": "open"}], waited_on_by=[12])
qs = {"repo": "alpha", "flows": [{"name": q["flow"], "issue": 9, "held_by": []}], "questions": [q],
      "merge_gates": [], "stops": []}
qentry = needs.queue({"alpha": qs}, {}, {}, NOW, with_entries=True)["entries"][0]
h.test_result("a question entry carries its dependants", qentry["waited_on_by"] == [12], str(qentry))
h.test_result("group_of: a non-stop or another class stays needs",
              needs.group_of("stop", other, s) == ("needs", "")
              and needs.group_of("question", dict(dep), s)[0] == "needs")
closed = snap([dep], states={5: "closed"})
h.test_result("a closed issue is finished, not waiting", needs.group_of("stop", dep, closed)[0] == "finished")

h.summarize_and_exit()
