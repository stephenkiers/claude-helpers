#!/usr/bin/env python3
"""T15: the not_fit stop class. It waits on a person, is not a broken merge, is never healed and never alerts."""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _test_harness import Harness  # noqa: E402

from scripts.flow3 import score, ticket_metrics as tm  # noqa: E402
from scripts.flow3.types import STOP_CLASSES  # noqa: E402
from scripts.tower import heals  # noqa: E402
from scripts.tower.stop_alert import StopAlerter  # noqa: E402

h = Harness("flow3 not_fit stop class")

h.test_result("T15 not_fit is a stop class", "not_fit" in STOP_CLASSES, str(STOP_CLASSES))
h.test_result("T15 STOP_BUCKET covers exactly STOP_CLASSES", set(tm.STOP_BUCKET) == set(STOP_CLASSES),
              str(set(tm.STOP_BUCKET) ^ set(STOP_CLASSES)))
h.test_result("T15 a not_fit wait counts as waiting on a person", tm.STOP_BUCKET.get("not_fit") == "person",
              str(tm.STOP_BUCKET.get("not_fit")))
h.test_result("T15 Tower never heals not_fit", "not_fit" in heals.NEVER_HEALED, str(heals.NEVER_HEALED))

for stage in ("worktree", "merge", "merge_gate"):
    h.test_result("T15 not_fit at %s is not a broken merge" % stage,
                  score.is_broken_merge("stop", stage, "not_fit") is False)

NOW = datetime(2026, 1, 10, tzinfo=timezone.utc)
item = {"cls": "not_fit", "stage": "worktree", "since": NOW.isoformat()}
parts = score.score_item(item, "stop", 50, NOW)
h.test_result("T15 a not_fit card scores with the question kind bonus and no broken-merge bonus",
              (parts.kind, parts.broken_merge) == (score.KIND_BONUS["question"], 0), str(parts.as_dict()))


def stop(issue, cls):
    return {"kind": "stop", "cls": cls, "repo": "alpha", "issue": issue, "flow": "f%d" % issue, "since": "t1",
            "stage": "worktree", "reason": "r"}


sent = []
alerter = StopAlerter(lambda title, body: sent.append(title))
count = alerter.poll([stop(1, "not_fit")])
h.test_result("T15 the first poll sends no alert for a not_fit stop", count == 0 and not sent, str(sent))
count = alerter.poll([stop(1, "not_fit"), stop(2, "not_fit"), stop(3, "check")])
h.test_result("T15 a later poll alerts for the ordinary stop only",
              count == 1 and len(sent) == 1 and "#3" in sent[0], str(sent))

h.summarize_and_exit()
