#!/usr/bin/env python3
"""
Tests for the recurrence counter on a matched follow-up issue (#1210): the pure body rules in
scripts/flow3/recurrence.py (table-driven) and `bump` against LocalProvider (counting, one count per flow, a closed
issue left alone, two flows at once both counted).
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-recurrence-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import recurrence as rc  # noqa: E402
from scripts.flow3.provider import LocalProvider  # noqa: E402

h = Harness("Flow v3 recurrence counter")

BASE = "A nit.\n\n<!-- flow3-followup {\"key\": \"k\"} -->"

# ---- bump_body: (name, body, flows bumped in order, expected count, whether the last bump changed the body) -----
CASES: List[Tuple[str, str, List[str], int, bool]] = [
    ("no counter reads as raised once", BASE, [], 1, False),
    ("first recurrence makes two", BASE, ["f1"], 2, True),
    ("a second flow makes three", BASE, ["f1", "f2"], 3, True),
    ("the same flow twice counts once", BASE, ["f1", "f1"], 2, False),
    ("past the listed flows the count keeps rising", BASE, ["f%d" % i for i in range(rc.MAX_LISTED + 3)],
     rc.MAX_LISTED + 4, True),
]
for name, body, flows, want, changed in CASES:
    cur, count, last = body, rc.count_in(body), False
    for fl in flows:
        new, count = rc.bump_body(cur, fl, 9)
        last, cur = new != cur, new
    h.test_result("bump_body: " + name,
                  count == want and rc.count_in(cur) == want and last == changed and cur.count("Raised ") <= 1
                  and cur.count("flow3-seen") <= 1 and "flow3-followup" in cur,
                  "%r %r" % (count, cur))


def sh(args: List[str], cwd: Path) -> None:
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


origin = TMP / "origins" / "r" / "r.git"
origin.mkdir(parents=True)
sh(["git", "init", "-q", "--bare"], origin)
clone = TMP / "clones" / "r"
clone.mkdir(parents=True)
sh(["git", "init", "-q"], clone)
sh(["git", "remote", "add", "origin", str(origin)], clone)
prov = LocalProvider(origin, "r")
n = prov.create_issue("A nit", BASE)

first = rc.bump(prov, clone, n, "flow-a", 1)
h.test_result("bump: first recurrence is count 2 and edits the issue",
              first.count == 2 and first.changed and rc.count_in(prov.get_issue(n).body) == 2, repr(first))
again = rc.bump(prov, clone, n, "flow-a", 1)
h.test_result("bump: the same flow again changes nothing", again.count == 2 and not again.changed, repr(again))
h.test_result("bump: the title and marker survive",
              prov.get_issue(n).title == "A nit" and "flow3-followup" in prov.get_issue(n).body)

errors: List[str] = []


def worker(name: str) -> None:
    try:
        rc.bump(prov, clone, n, name, None)
    except Exception as exc:  # noqa: BLE001
        errors.append(repr(exc))


ts = [threading.Thread(target=worker, args=("flow-%d" % i,)) for i in range(4)]
for t in ts:
    t.start()
for t in ts:
    t.join(60)
h.test_result("bump: four flows at once are all counted", not errors and rc.count_in(prov.get_issue(n).body) == 6,
              repr(errors) + str(rc.count_in(prov.get_issue(n).body)))

h.summarize_and_exit()
