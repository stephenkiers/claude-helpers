#!/usr/bin/env python3
"""Tower #664: store.append_jsonl_bounded keeps a JSON-lines file bounded.

append_jsonl_bounded(path, row, keep, high_water) appends one line under flock; once the file
holds more than high_water lines it is rewritten in place with only the newest `keep` lines, in
order. ValueError if keep < 1 or high_water < keep.
"""
import json
import multiprocessing
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="tower-timings-bound-")).resolve()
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


def _writer(path: str, wid: int, count: int) -> None:
    for i in range(count):
        store.append_jsonl_bounded(path, {"w": wid, "i": i}, 5, 8)


def t_concurrent() -> bool:
    p = TMP / "conc" / "a.jsonl"
    p.parent.mkdir(parents=True)
    ctx = multiprocessing.get_context("fork")
    writers, count, keep = 4, 40, 5
    procs = [ctx.Process(target=_writer, args=(str(p), w, count)) for w in range(writers)]
    for pr in procs:
        pr.start()
    for pr in procs:
        pr.join(60)
    if any(pr.exitcode != 0 for pr in procs):
        return False
    raw = p.read_text().splitlines()
    rows = [json.loads(x) for x in raw]  # raises on any corrupt line
    if not (keep <= len(rows) <= 8):
        return False
    present = {(r["w"], r["i"]) for r in rows}
    # a writer's last row may be missing only if it was trimmed by newer rows
    for w in range(writers):
        if (w, count - 1) not in present and len(rows) < keep:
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
