#!/usr/bin/env python3
"""tickets.mark_launched / launch_failed: a removed row stays as it is; a queued row is updated as before."""

from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import datetime
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-removed-row-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402

h = Harness("flow3 tickets removed row")

NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)


def row_of(repo: str, issue: int) -> dict:
    return next(r for r in tickets.load(repo) if r["issue"] == issue)


# --- T13: a removed row is left unchanged -------------------------------------------------------
CALLS = [
    ("mark_launched", lambda repo: tickets.mark_launched(repo, 1, NOW)),
    ("launch_failed", lambda repo: tickets.launch_failed(repo, 1, "boom", NOW)),
]
for name, call in CALLS:
    repo = f"removed_{name}"
    tickets.add(repo, 1, "gone")
    tickets.remove(repo, 1)
    before = row_of(repo, 1)
    got = call(repo)
    h.test_result(f"{name} returns the removed row unchanged", got == before, f"got {got}, before {before}")
    h.test_result(f"{name} leaves the stored removed row unchanged", row_of(repo, 1) == before,
                  f"after {row_of(repo, 1)}, before {before}")

# --- T13: a queued row is still updated ---------------------------------------------------------
repo = "queued"
tickets.add(repo, 1, "waiting")
got = tickets.launch_failed(repo, 1, "boom", NOW)
stored = row_of(repo, 1)
h.test_result("launch_failed counts an attempt on a queued row and backs it off",
              got == stored and stored["state"] == "queued" and stored["attempts"] == 1
              and stored["last_error"] == "boom"
              and stored["next_attempt_at"] == (NOW + datetime.timedelta(seconds=30)).isoformat(),
              f"got {got}, stored {stored}")
got = tickets.mark_launched(repo, 1, NOW)
stored = row_of(repo, 1)
h.test_result("mark_launched launches a queued row",
              got == stored and stored["state"] == "launched" and stored["launched_at"] == NOW.isoformat()
              and stored["next_attempt_at"] is None,
              f"got {got}, stored {stored}")

h.summarize_and_exit()
