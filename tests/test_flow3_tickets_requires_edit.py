#!/usr/bin/env python3
"""tickets.set_requires: replace a queued Tower row's requirements; refusals leave the registry untouched."""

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
tickets.ensure(repo, 8, "flow3 done", state="done", source="flow3")

# (name, issue, requires, message fragments)
REFUSALS = [
    ("a launched row", 1, [7], ["already launched", "tower hold 1 --repo r5"]),
    ("a done row", 2, [7], ["already done"]),
    ("a removed row", 3, [7], ["not recorded"]),
    ("an issue with no row", 99, [7], ["not recorded"]),
    ("a flow3-source row", 4, [7], ["not queued by Tower"]),
    ("a flow3-source done row", 8, [7], ["not queued by Tower"]),
    ("the issue itself", 7, [7], ["dependency cycle: #7 -> #7"]),
    ("a cycle through another row", 5, [6], ["dependency cycle: #5 -> #6 -> #5"]),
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

# --- ready_to_close: a changed list goes back to queued in the same write -----------------------
repo = "r14"
tickets.add(repo, 20, "epic", requires=[21], kind="epic")
tickets.set_state(repo, 20, "ready_to_close")
tickets.set_requires(repo, 20, [21, 22])
h.test_result("a ready_to_close row whose list changes goes back to queued",
              row_of(repo, 20)["state"] == "queued" and row_of(repo, 20)["requires"] == [21, 22],
              str(row_of(repo, 20)))
tickets.set_state(repo, 20, "ready_to_close")
tickets.set_requires(repo, 20, [22, 21])  # same members, new order
h.test_result("a ready_to_close row whose list is the same stays ready_to_close",
              row_of(repo, 20)["state"] == "ready_to_close", str(row_of(repo, 20)))
tickets.set_requires(repo, 20, [])
h.test_result("clearing a ready_to_close row's list ([]) goes back to queued",
              row_of(repo, 20)["state"] == "queued" and row_of(repo, 20)["requires"] == [],
              str(row_of(repo, 20)))

# --- T16: adding an already recorded issue points at `tower requires` ---------------------------
repo = "r16"
tickets.add(repo, 1, "one")
tickets.add(repo, 2, "two")
tickets.mark_launched(repo, 2, datetime.datetime.now(datetime.timezone.utc))
tickets.add(repo, 3, "three")
tickets.set_state(repo, 3, "done")


def add_error(issue: int) -> str:
    try:
        tickets.add(repo, issue, "again")
    except ValueError as exc:
        return str(exc)
    return ""


err16 = add_error(1)
h.test_result("re-adding a live Tower row names 'already recorded' and 'tower requires'",
              "already recorded" in err16 and "tower requires" in err16, f"error={err16!r}")
h.test_result("a queued row's remedy is the runnable requires command with --repo",
              "python3 -m scripts.tower requires 1 --repo r16 --on A,B" in err16, f"error={err16!r}")
err16_launched = add_error(2)
h.test_result("a launched row names hold with the repo and says requires cannot change it",
              "already recorded" in err16_launched and "tower requires" in err16_launched
              and "python3 -m scripts.tower hold 2 --repo r16" in err16_launched, f"error={err16_launched!r}")
err16_done = add_error(3)
h.test_result("a done row says requires cannot change it and gives no command",
              "already recorded" in err16_done and "tower requires" in err16_done
              and "tower hold" not in err16_done and "--on" not in err16_done, f"error={err16_done!r}")

h.summarize_and_exit()
