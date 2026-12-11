#!/usr/bin/env python3
"""Tower timings: the timing log (record, threshold, slow, read_recent, summarise).

Log line: {"v": 1, "time": ISO, "kind": "tick"|"snapshot", "repo", "ms", "flows", "read_ms" (tick)}
in $TOWER_HOME/<repo>/timings.jsonl. TOWER_HOME is always a temporary directory.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-timings-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import timings  # noqa: E402

H = Harness("Tower timings: log, threshold, summary")

_counter = [0]


def check(name: str, fn: Any) -> None:
    try:
        ok = fn()
        H.test_result(name, ok is not False)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def new_repo() -> str:
    _counter[0] += 1
    return "repo%d" % _counter[0]


def log_file(repo: str) -> Path:
    return Path(os.environ["TOWER_HOME"]) / repo / "timings.jsonl"


def write_lines(repo: str, lines: list) -> None:
    p = log_file(repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(ln + "\n" for ln in lines))


def row(kind: str, ms: Any, read_ms: Any = None, flows: int = 3) -> str:
    return json.dumps({"v": 1, "time": "2026-01-02T03:04:05+00:00", "kind": kind, "repo": "x",
                       "ms": ms, "flows": flows, "read_ms": read_ms})


# ---- T1 ----------------------------------------------------------------------

def t_record_writes_one_line() -> bool:
    repo = new_repo()
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    timings.record(repo, "tick", 12.3, 4, read_ms=5.5, now=now)
    lines = log_file(repo).read_text().splitlines()
    if len(lines) != 1:
        return False
    d = json.loads(lines[0])
    return (d["v"] == 1 and d["kind"] == "tick" and d["repo"] == repo and d["ms"] == 12.3
            and d["flows"] == 4 and d["read_ms"] == 5.5
            and isinstance(d["time"], str) and d["time"].startswith("2026-01-02T03:04:05"))


def t_record_time_is_iso() -> bool:
    repo = new_repo()
    timings.record(repo, "snapshot", 1.0, None)
    d = json.loads(log_file(repo).read_text().splitlines()[0])
    datetime.fromisoformat(d["time"].replace("Z", "+00:00"))
    return d["kind"] == "snapshot" and d["flows"] is None


def t_record_appends_in_order() -> bool:
    repo = new_repo()
    timings.record(repo, "tick", 1.0, 1, read_ms=0.5)
    timings.record(repo, "snapshot", 2.0, 2)
    rows = [json.loads(ln) for ln in log_file(repo).read_text().splitlines()]
    return [(r["kind"], r["ms"]) for r in rows] == [("tick", 1.0), ("snapshot", 2.0)]


# ---- T5 ----------------------------------------------------------------------

def t_threshold() -> bool:
    return (timings.threshold_ms(5) == 500.0 and timings.threshold_ms(2) == 200.0
            and timings.threshold_ms(0) is None and timings.threshold_ms(-1) is None
            and timings.threshold_ms(None) is None)


def t_slow() -> bool:
    return (timings.slow(500.0, 5) is False and timings.slow(500.1, 5) is True
            and timings.slow(200.1, 2) is True and timings.slow(None, 5) is False
            and timings.slow(900, None) is False)


# ---- T6 ----------------------------------------------------------------------

class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.records: list = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def t_record_unwritable_does_not_raise() -> bool:
    repo = new_repo()
    home = Path(os.environ["TOWER_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / repo).write_text("i am a file, not a directory")
    handler = _Capture()
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        timings.record(repo, "tick", 1.0, 1, read_ms=0.5)
    finally:
        root.removeHandler(handler)
    return len(handler.records) >= 1


# ---- T7 ----------------------------------------------------------------------

def t_read_recent_skips_bad_rows() -> bool:
    repo = new_repo()
    write_lines(repo, [
        row("tick", 10.0),
        "this is not json {",
        row("bogus", 5.0),
        row("tick", -3.0),
        row("tick", "fast"),
        row("snapshot", 20.0),
        row("tick", 30.0),
    ])
    got = timings.read_recent(repo)
    return ([r["ms"] for r in got["tick"]] == [10.0, 30.0]
            and [r["ms"] for r in got["snapshot"]] == [20.0]
            and "bogus" not in got)


def t_summarise_odd() -> bool:
    s = timings.summarise([{"ms": 10.0}, {"ms": 30.0}, {"ms": 20.0}])
    return s == {"n": 3, "median_ms": 20.0, "max_ms": 30.0}


def t_summarise_even() -> bool:
    s = timings.summarise([{"ms": 40.0}, {"ms": 10.0}, {"ms": 30.0}, {"ms": 20.0}])
    return s == {"n": 4, "median_ms": 25.0, "max_ms": 40.0}


def t_summarise_single() -> bool:
    return timings.summarise([{"ms": 7.5}]) == {"n": 1, "median_ms": 7.5, "max_ms": 7.5}


def t_summarise_empty() -> bool:
    return timings.summarise([]) is None


def t_read_recent_missing() -> bool:
    return timings.read_recent(new_repo()) == {}


# ---- T8 ----------------------------------------------------------------------

def t_read_recent_limit_and_read_group() -> bool:
    repo = new_repo()
    write_lines(repo, [
        row("tick", 1.0, read_ms=0.1),
        row("tick", 2.0, read_ms=0.2),
        row("tick", 3.0, read_ms=0.3),
        row("snapshot", 4.0),
        row("snapshot", 5.0),
        row("snapshot", 6.0),
    ])
    got = timings.read_recent(repo, limit=2)
    s = timings.summarise(got["read"])
    return ([r["ms"] for r in got["tick"]] == [2.0, 3.0]
            and [r["ms"] for r in got["snapshot"]] == [5.0, 6.0]
            and len(got["read"]) == 2
            and s is not None and s["max_ms"] == 0.3 and s["median_ms"] == 0.25)


TESTS = [
    ("record writes one JSON line with v, time, kind, repo, ms, flows, read_ms", t_record_writes_one_line),
    ("record writes an ISO time and a null flow count", t_record_time_is_iso),
    ("Two record calls append two lines in order", t_record_appends_in_order),
    ("threshold_ms is 10% of the poll in ms, None for bad polls", t_threshold),
    ("slow is strict and False when either side is None", t_slow),
    ("record does not raise when the repo directory is unwritable, and logs a warning", t_record_unwritable_does_not_raise),
    ("read_recent skips garbage lines, unknown kinds and bad ms", t_read_recent_skips_bad_rows),
    ("summarise gives median and max for an odd count", t_summarise_odd),
    ("summarise averages the two middle values for an even count", t_summarise_even),
    ("summarise of a single row", t_summarise_single),
    ("summarise of no rows is None", t_summarise_empty),
    ("read_recent of a missing file is {}", t_read_recent_missing),
    ("read_recent(limit=2) keeps the last 2 per kind and builds a read group", t_read_recent_limit_and_read_group),
]

for _name, _fn in TESTS:
    check(_name, _fn)

H.summarize_and_exit()
