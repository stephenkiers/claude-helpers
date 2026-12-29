#!/usr/bin/env python3
"""Tower's queue can put away any parked kind, says what that drops, and lists a question's dependants."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.tower import needs  # noqa: E402

h = Harness("Tower Needs you: put away")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
TOKEN = "0a1b2c3d4e5f"


def info(status):
    """A put-away summary as flow3 reports it (put_away.summary)."""
    return {"status": status, "questions": [{"id": "q1", "text": "Which store?"}], "pr": 4711,
            "steps": [{"id": "s1", "text": "Sign the form"}], "panel_waiting": False, "agents": [],
            "unknown": [], "merged_hint": False, "token": TOKEN}


def item(**extra):
    return {"flow": "5-x-abc", "repo": "alpha", "issue": 5, "title": "T5", "stage": "implement",
            "since": "2026-12-01T11:00:00+00:00", **extra}


KINDS = (("a question", "question", "waiting_human", {}),
         ("a merge gate", "merge_gate", "merge_gate", {}),
         ("human steps", "human_steps", "waiting_human", {}),
         ("a stop", "stop", "stopped", {"cls": "check"}),
         ("a dead driver", "stop", "running", {"cls": "driver-died"}))

for label, kind, status, extra in KINDS:
    pa = needs.put_away(kind, item(put_away_info=info(status), **extra), "alpha")
    drops = json.dumps(pa.get("drops"))
    h.test_result("%s can be put away" % label,
                  pa["can"] is True and "abandon 5" in pa["command"] and "--repo alpha" in pa["command"], str(pa))
    h.test_result("%s says what putting it away drops" % label,
                  all(part in drops for part in (TOKEN, "Which store?", "Sign the form", "4711")), str(pa))

    pa = needs.put_away(kind, item(**extra), "alpha")
    plain_stop = extra.get("cls") == "check"
    h.test_result("%s with no summary %s be put away" % (label, "can still" if plain_stop else "cannot"),
                  pa["can"] is plain_stop and pa.get("drops", "missing") is None
                  and (plain_stop or bool(pa["why"])), str(pa))

snap = {"repo": "alpha", "flows": [{"name": "5-x-abc", "issue": 5, "held_by": []}], "merge_gates": [], "stops": [],
        "questions": [item(cards=[{"id": "q1", "status": "open"}], waited_on_by=[101],
                           put_away_info=info("waiting_human"))]}
entry = needs.queue({"alpha": snap}, {}, {}, NOW, with_entries=True)["entries"][0]
h.test_result("a question entry carries its dependants", entry["waited_on_by"] == [101], str(entry))

h.summarize_and_exit()
