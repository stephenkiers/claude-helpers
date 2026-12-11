#!/usr/bin/env python3
"""
Tower T15: `tower timings` (cli.main(['timings'])).

Empty TOWER_HOME: prints 'no timings recorded yet', exit 0.
With records (<TOWER_HOME>/<repo>/timings.jsonl): first line 'recent = last 100 records per repo and kind',
then one row per (repo, kind) with columns repo, kind, n, median_ms, max_ms.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import io
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-cli-timings-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

h = Harness("Tower CLI timings")

try:
    from scripts.tower import cli  # noqa: E402
except Exception as exc:  # expected before the implementation exists
    h.test_result("scripts.tower.cli imports", False, repr(exc))
    h.summarize_and_exit()


def run(argv: List[str]) -> Tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def write_log(home: Path, repo: str, kind: str, values: List[float]) -> None:
    d = home / repo
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "timings.jsonl", "a", encoding="utf-8") as f:
        for i, ms in enumerate(values):
            row: Dict[str, Any] = {"v": 1, "time": "2026-01-01T00:00:%02dZ" % i, "kind": kind,
                                   "repo": repo, "ms": ms, "flows": 3}
            if kind == "tick":
                row["read_ms"] = ms / 2
            f.write(json.dumps(row) + "\n")


# ---- empty TOWER_HOME ----
empty = TMP / "empty"
empty.mkdir()
os.environ["TOWER_HOME"] = str(empty)
code, out, err = run(["timings"])
h.test_result("empty home: exit 0", code == 0, "code=%r err=%r" % (code, err))
h.test_result("empty home: says no timings recorded yet", "no timings recorded yet" in out, repr(out))

# ---- with records ----
home = TMP / "full"
home.mkdir()
os.environ["TOWER_HOME"] = str(home)
write_log(home, "alpha", "tick", [10.0, 30.0, 20.0])            # n=3 median 20 max 30
write_log(home, "alpha", "snapshot", [5.0, 7.0, 9.0, 100.0, 50.0])  # n=5 median 9 max 100
write_log(home, "beta", "tick", [4.5])                          # n=1 median 4.5 max 4.5

code, out, err = run(["timings"])
h.test_result("records: exit 0", code == 0, "code=%r err=%r" % (code, err))
lines = [ln for ln in out.splitlines() if ln.strip()]
h.test_result("records: first line is the recent header",
              bool(lines) and lines[0].strip() == "recent = last 100 records per repo and kind", repr(out))
h.test_result("records: no 'no timings' message", "no timings recorded yet" not in out, repr(out))


def row_for(repo: str, kind: str) -> List[str]:
    rows = [ln.split() for ln in lines[1:] if ln.split()[:2] == [repo, kind]]
    return rows[0] if len(rows) == 1 else []


def check(repo: str, kind: str, n: int, median: float, mx: float) -> None:
    name = "row %s/%s" % (repo, kind)
    r = row_for(repo, kind)
    ok = False
    if len(r) >= 5:
        try:
            ok = int(r[2]) == n and float(r[3]) == median and float(r[4]) == mx
        except ValueError:
            ok = False
    h.test_result(name, ok, "got %r" % (r,))


check("alpha", "tick", 3, 20.0, 30.0)
check("alpha", "snapshot", 5, 9.0, 100.0)
check("beta", "tick", 1, 4.5, 4.5)

data_keys = [tuple(ln.split()[:2]) for ln in lines[1:] if ln.split()[:1] in (["alpha"], ["beta"])]
recorded = [k for k in data_keys if k[1] != "read"]
h.test_result(
    "records: exactly one row per (repo, kind)",
    len(recorded) == 3 and len(set(data_keys)) == len(data_keys),
    repr(out),
)

h.summarize_and_exit()
