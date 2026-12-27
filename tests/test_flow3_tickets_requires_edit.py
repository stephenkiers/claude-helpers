#!/usr/bin/env python3
"""tickets.set_requires: replace a queued Tower row's requirements; refusals leave the registry untouched."""

from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-requires-edit-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402

h = Harness("flow3 tickets set_requires")


def row_of(repo: str, issue: int) -> dict:
    return next(r for r in tickets.load(repo) if r["issue"] == issue)


def registry_bytes(repo: str) -> bytes:
    return tickets.registry_path(repo).read_bytes()


# --- T4: replace, not union ---------------------------------------------------------------------
tickets.add("r4", 10, "a")
tickets.add("r4", 11, "b", requires=[10], requires_source={"10": "body"})
tickets.add("r4", 12, "c")
got = tickets.set_requires("r4", 11, [12])
h.test_result("replaces requires and returns the row",
              got["issue"] == 11 and got["requires"] == [12] and row_of("r4", 11)["requires"] == [12],
              f"got {got}")
h.test_result("requires_source removed", "requires_source" not in row_of("r4", 11), str(row_of("r4", 11)))
tickets.set_requires("r4", 11, [])
h.test_result("an empty list clears requires", row_of("r4", 11)["requires"] == [], str(row_of("r4", 11)))

for state in ("launch_failed", "ready_to_close"):
    repo = f"r4_{state}"
    tickets.add(repo, 1, "x", requires=[2])
    tickets.set_state(repo, 1, state)
    tickets.set_requires(repo, 1, [3])
    h.test_result(f"works on a {state} row", row_of(repo, 1)["requires"] == [3], str(row_of(repo, 1)))

# --- T5: refusals leave tickets.json byte-identical ---------------------------------------------
repo = "r5"
tickets.add(repo, 1, "launched")
tickets.mark_launched(repo, 1, __import__("datetime").datetime.now(__import__("datetime").timezone.utc))
tickets.add(repo, 2, "done")
tickets.set_state(repo, 2, "done")
tickets.add(repo, 3, "removed")
tickets.remove(repo, 3)
tickets.ensure(repo, 4, "flow3 row", state="launched", source="flow3")
tickets.add(repo, 5, "queued five")
tickets.add(repo, 6, "queued six", requires=[5])
tickets.add(repo, 7, "queued seven")

# (name, issue, requires, message fragments)
REFUSALS = [
    ("a launched row", 1, [7], ["launched", "hold"]),
    ("a done row", 2, [7], []),
    ("a removed row", 3, [7], []),
    ("an issue with no row", 99, [7], []),
    ("a flow3-source row", 4, [7], []),
    ("the issue itself", 7, [7], []),
    ("a cycle through another row", 5, [6], []),
]
for name, issue, requires, fragments in REFUSALS:
    before = registry_bytes(repo)
    try:
        tickets.set_requires(repo, issue, requires)
        err = None
    except ValueError as exc:
        err = str(exc)
    h.test_result(f"refuses {name}", err is not None and all(f in err for f in fragments),
                  f"error={err!r}")
    h.test_result(f"{name}: registry unchanged", registry_bytes(repo) == before, "bytes differ")

# --- T16: adding an already recorded issue points at `tower requires` ---------------------------
tickets.add("r16", 1, "one")
try:
    tickets.add("r16", 1, "one again")
    err16 = ""
except ValueError as exc:
    err16 = str(exc)
h.test_result("re-adding a live Tower row names 'already recorded' and 'tower requires'",
              "already recorded" in err16 and "tower requires" in err16, f"error={err16!r}")

h.summarize_and_exit()
