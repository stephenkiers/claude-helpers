#!/usr/bin/env python3
"""A bad control.json hides no pending stop from Needs you: Tower cannot tell whether the repo is paused."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-unreadable-heals-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3-home").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import heals  # noqa: E402

H = Harness("Tower: heals overlay with an unreadable control.json")
NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
SNAP = {"stops": [{"issue": 1, "cls": "limit", "reason": "fake limit stop", "since": "2026-12-07T11:00:00+00:00",
                   "flow": "1-x-aaaa"}], "questions": []}

# name, control.json content, whether the pending stop is hidden
CASES = [
    ("valid and not paused", '{"paused": false}', True),
    ("truncated JSON", '{"paused": tr', False),
    ("not JSON at all", "not json", False),
    ("valid JSON that is not an object", "[]", False),
]


for index, (name, control, hidden) in enumerate(CASES):
    repo = "ov%d" % index
    home = TMP / "tower-home" / repo
    home.mkdir(parents=True)
    (home / "heals.json").write_text(json.dumps({"updated": NOW.isoformat(), "pending": [1]}))
    (home / "control.json").write_text(control)
    got = heals.overlay(repo, SNAP, NOW)
    issues = [s["issue"] for s in got["stops"]]
    H.test_result("overlay: control.json %s %s the pending stop" % (name, "hides" if hidden else "shows"),
                  issues == ([] if hidden else [1]), str(got))

H.summarize_and_exit()
