#!/usr/bin/env python3
"""Tower #664: append_jsonl_bounded still trims to the newest `keep` lines when the per-path
line-count cache is cleared between calls (a fresh process has no cache)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-store-bounded-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import store  # noqa: E402

H = Harness("Tower #664: bounded append with cleared cache")

path = TMP / "rows.jsonl"
for i in range(12):
    store._LINE_COUNTS.clear()
    store.append_jsonl_bounded(path, {"i": i}, keep=3, high_water=5)

rows = [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]
H.test_result("file never grows past high_water with the cache cleared each call",
              len(rows) <= 5, repr(rows))
H.test_result("the newest rows survive, in order", [r["i"] for r in rows][-3:] == [9, 10, 11], repr(rows))

H.summarize_and_exit()
