#!/usr/bin/env python3
"""Tower #664: store.append_jsonl_bounded keeps a JSON-lines file bounded.

append_jsonl_bounded(path, row, keep, high_water) appends one line under flock; once the file
holds more than high_water lines it is rewritten in place with only the newest `keep` lines, in
order. ValueError if keep < 1 or high_water < keep.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import multiprocessing
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-timings-bound-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import store  # noqa: E402

H = Harness("Tower #664: append_jsonl_bounded")


def check(name: str, fn: Any) -> None:
    try:
        ok = fn()
        H.test_result(name, ok is not False)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def lines(path: Path) -> list:
    return [json.loads(x) for x in path.read_text().splitlines()]


def t_bound_and_trim() -> bool:
    p = TMP / "bound" / "a.jsonl"
    for i in range(1, 6):
        store.append_jsonl_bounded(p, {"n": i}, 3, 5)
    if [r["n"] for r in lines(p)] != [1, 2, 3, 4, 5]:
        return False
    store.append_jsonl_bounded(p, {"n": 6}, 3, 5)
    if [r["n"] for r in lines(p)] != [4, 5, 6]:
        return False
    for i in range(7, 40):
        store.append_jsonl_bounded(p, {"n": i}, 3, 5)
        rows = [r["n"] for r in lines(p)]
        if len(rows) > 5 or rows != list(range(i - len(rows) + 1, i + 1)):
            return False
    return True


def t_bad_args() -> bool:
    p = TMP / "bad" / "a.jsonl"
    for keep, high in ((0, 5), (-1, 5), (3, 2), (5, 4)):
        try:
            store.append_jsonl_bounded(p, {"n": 1}, keep, high)
        except ValueError:
            continue
        return False
    # keep == high_water is allowed
    store.append_jsonl_bounded(p, {"n": 1}, 2, 2)
    return True


def _writer(path: str, wid: int, count: int, keep: int, high: int) -> None:
    for i in range(count):
        store.append_jsonl_bounded(path, {"w": wid, "i": i}, keep, high)


def _run_writers(p: Path, writers: int, count: int, keep: int, high: int) -> list:
    ctx = multiprocessing.get_context("fork")
    procs = [ctx.Process(target=_writer, args=(str(p), w, count, keep, high)) for w in range(writers)]
    for pr in procs:
        pr.start()
    for pr in procs:
        pr.join(60)
    if any(pr.exitcode != 0 for pr in procs):
        raise RuntimeError("writer process failed")
    return [json.loads(x) for x in p.read_text().splitlines()]  # raises on any corrupt line


def t_concurrent() -> bool:
    writers, count = 4, 40
    # No loss: bounds larger than total writes, so nothing may be trimmed.
    p = TMP / "conc-noloss" / "a.jsonl"
    p.parent.mkdir(parents=True)
    rows = _run_writers(p, writers, count, 200, 300)
    if len(rows) != writers * count:
        return False
    if {(r["w"], r["i"]) for r in rows} != {(w, i) for w in range(writers) for i in range(count)}:
        return False
    # Small bound: survivors must be a suffix of the global order. Any row written after a
    # surviving row also survives, so each writer's surviving rows are a tail of its sequence.
    p = TMP / "conc-bound" / "a.jsonl"
    p.parent.mkdir(parents=True)
    keep, high = 5, 8
    rows = _run_writers(p, writers, count, keep, high)
    if not (keep <= len(rows) <= high):
        return False
    for w in range(writers):
        seq = [r["i"] for r in rows if r["w"] == w]
        if seq and seq != list(range(seq[0], count)):
            return False
    # per-writer order is preserved
    for w in range(writers):
        seq = [r["i"] for r in rows if r["w"] == w]
        if seq != sorted(seq):
            return False
    return True


check("T2 trims to newest keep rows past high_water", t_bound_and_trim)
check("T3 ValueError for keep < 1 or high_water < keep", t_bad_args)
check("T4 concurrent writers leave no corrupt line", t_concurrent)

H.summarize_and_exit()
