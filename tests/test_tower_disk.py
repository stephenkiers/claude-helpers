#!/usr/bin/env python3
"""Tower disk report (T13): worktree sizes beside ticket state. Report only, deletes nothing.

Assumed interface (the implementation must conform; this file is the contract)
-----------------------------------------------------------------------------
``report(repo, flows, now=None) -> list[dict]``
    ``repo``: plain repo name ("alpha"). ``flows``: flow dicts shaped like the rows of
    scripts.tower.reader.snapshot()["flows"] (keys used: name, repo, issue, stage, status,
    last_activity). ``now``: timezone-aware datetime, default the real current UTC time. It is
    the clock for time in state AND for cache age.

Worktree path: the flow dict's "worktree" key when it is a non-empty string, else
``scripts.tower.reader.worktree_path(flow)`` (state.json under FLOW3_HOME). A flow with no
worktree at all (neither source gives one) gets no row. One row per remaining flow, in input order.

Row keys (extra keys allowed):
    flow          the flow name (str, flow["name"])
    issue         flow["issue"]
    worktree      the path string used
    gone          bool, True when that path does not exist (not an error; nothing raised)
    size_kb       int, ``du -sk`` of the worktree (real du on temp dirs is fine); 0 when gone
    build_dirs    {name: kb} for each of target, node_modules, dist, .venv that exists directly
                  inside the worktree (absent ones are omitted; {} when none, or when gone)
    status, stage copied from the flow dict
    in_state_secs float, scripts.tower.timeline.in_state_secs(repo, flow, now)
    suggestion    'gone' when the worktree is missing; else 'remove' when status == "done";
                  else 'drop build output' when status == "waiting_human" and in_state_secs is
                  more than 86400 (one day); else 'keep'. 'gone' wins over everything.

Cache: ``$TOWER_HOME/<repo>/disk-cache.json`` (inner shape private) holds sizes for 10 minutes,
keyed by worktree path; an entry is reused when now - cached_at < 600 seconds (cached_at taken
from the ``now`` passed in), otherwise du is run again. Only sizes (size_kb, build_dirs) are
cached; status, stage, in_state_secs and suggestion are always recomputed from the flow dict.

The module never removes anything: no os.remove/unlink/rmtree/rmdir calls, no "rm" argv.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import ast
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-disk-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import disk  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
h = Harness("Tower disk report")
KB = 1024


def flow(name, issue, stage, status, last_activity="", worktree=None, repo="alpha"):
    f = {"name": name, "repo": repo, "issue": issue, "stage": stage, "status": status,
         "last_activity": last_activity}
    if worktree is not None:
        f["worktree"] = str(worktree)
    return f


def make_wt(name, files):
    """files: {relative path: size in bytes}. Returns the worktree Path."""
    wt = TMP / "wt" / name
    wt.mkdir(parents=True)
    for rel, size in files.items():
        p = wt / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
    return wt


def snapshot_tree(root):
    return sorted((str(p.relative_to(root)), p.stat().st_size if p.is_file() else -1)
                  for p in root.rglob("*"))


def by_flow(rows, name):
    got = [r for r in rows if r.get("flow") == name]
    return got[0] if got else None


def hours_ago(n):
    return (NOW - timedelta(hours=n)).isoformat()


# --- acceptance: no function in the module removes a file (static)
src = Path(disk.__file__).read_text()
tree = ast.parse(src)
BANNED_ATTRS = {"remove", "unlink", "rmtree", "rmdir", "removedirs"}
bad_calls = []
bad_literals = []
for node in ast.walk(tree):
    if isinstance(node, ast.Call):
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
        if name in BANNED_ATTRS:
            bad_calls.append("%s@%d" % (name, node.lineno))
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in ("rm", "rmdir", "unlink"):
        bad_literals.append("%r@%d" % (node.value, node.lineno))
h.test_result("no call to remove/unlink/rmtree/rmdir in the module source", not bad_calls, str(bad_calls))
h.test_result("no 'rm' argv literal in the module source", not bad_literals, str(bad_literals))

# --- scope: sizes, build dirs
wt1 = make_wt("one", {"src/a.txt": 100 * KB, "node_modules/pkg/big.bin": 300 * KB, "target/obj": 200 * KB,
                      "dist/out.js": 50 * KB, ".venv/lib/x": 40 * KB, "docs/other/y": 10 * KB})
wt2 = make_wt("two", {"a.txt": 20 * KB})
before1, before2 = snapshot_tree(wt1), snapshot_tree(wt2)

f_one = flow("1-one", 1, "implement", "running", hours_ago(1), worktree=wt1)
f_two = flow("2-two", 2, "ship", "done", hours_ago(1), worktree=wt2)
rows = disk.report("alpha", [f_one, f_two], NOW)
r1, r2 = by_flow(rows, "1-one"), by_flow(rows, "2-two")
h.test_result("report returns one row per flow with a worktree, keyed by flow name",
              isinstance(rows, list) and len(rows) == 2 and r1 is not None and r2 is not None, str(rows))
r1 = r1 or {}
r2 = r2 or {}
h.test_result("row carries issue, worktree, status and stage",
              r1.get("issue") == 1 and r1.get("worktree") == str(wt1) and r1.get("status") == "running"
              and r1.get("stage") == "implement", str(r1))
h.test_result("size_kb covers the whole worktree",
              isinstance(r1.get("size_kb"), int) and 700 <= r1["size_kb"] < 900, str(r1.get("size_kb")))
bd = r1.get("build_dirs") or {}
h.test_result("build dir sizes are reported for target, node_modules, dist and .venv",
              set(bd) == {"target", "node_modules", "dist", ".venv"}, str(bd))
h.test_result("build dir sizes are in kilobytes",
              300 <= bd.get("node_modules", 0) < 340 and 200 <= bd.get("target", 0) < 240
              and 50 <= bd.get("dist", 0) < 90 and 40 <= bd.get(".venv", 0) < 80, str(bd))
h.test_result("a worktree with no build dirs reports an empty build_dirs", r2.get("build_dirs") == {},
              str(r2.get("build_dirs")))
h.test_result("gone is False for an existing worktree", r1.get("gone") is False and r2.get("gone") is False)

# --- scope: time in state comes from the timeline module
h.test_result("in_state_secs is time since last_activity when the timeline has no row",
              abs(float(r1.get("in_state_secs", -1)) - 3600.0) < 1.0, str(r1.get("in_state_secs")))
from scripts.tower import timeline  # noqa: E402

timeline.observe("alpha", [f_one], NOW - timedelta(hours=5))
rows_t = disk.report("alpha", [f_one], NOW)
h.test_result("in_state_secs uses the timeline's last row when there is one",
              abs(float(rows_t[0].get("in_state_secs", -1)) - 5 * 3600.0) < 1.0, str(rows_t[0].get("in_state_secs")))

# --- acceptance: a done flow suggests remove
h.test_result("a done flow suggests remove", r2.get("suggestion") == "remove", str(r2.get("suggestion")))

# --- scope: waiting on the human for over a day suggests drop build output; otherwise keep
wt_w = make_wt("waiting", {"a.txt": 5 * KB, "node_modules/x": 5 * KB})
wt_w2 = make_wt("waiting-short", {"a.txt": 5 * KB})
wt_w3 = make_wt("waiting-edge", {"a.txt": 5 * KB})
wt_r = make_wt("running-old", {"a.txt": 5 * KB})
fw = flow("3-w", 3, "plan", "waiting_human", hours_ago(30), worktree=wt_w)
fw2 = flow("4-w", 4, "plan", "waiting_human", hours_ago(20), worktree=wt_w2)
fw3 = flow("5-w", 5, "plan", "waiting_human", hours_ago(24 + 1 / 60.0), worktree=wt_w3)
fr = flow("6-r", 6, "implement", "running", hours_ago(100), worktree=wt_r)
rows_w = disk.report("alpha", [fw, fw2, fw3, fr], NOW)
h.test_result("waiting on the human for 30 hours suggests drop build output",
              by_flow(rows_w, "3-w")["suggestion"] == "drop build output", str(by_flow(rows_w, "3-w")))
h.test_result("waiting on the human for 20 hours suggests keep",
              by_flow(rows_w, "4-w")["suggestion"] == "keep", str(by_flow(rows_w, "4-w")))
h.test_result("waiting on the human just past one day suggests drop build output",
              by_flow(rows_w, "5-w")["suggestion"] == "drop build output", str(by_flow(rows_w, "5-w")))
h.test_result("a running flow suggests keep however long it has run",
              by_flow(rows_w, "6-r")["suggestion"] == "keep", str(by_flow(rows_w, "6-r")))
h.test_result("suggestion is always one of the four values",
              all(r["suggestion"] in ("remove", "drop build output", "keep", "gone") for r in rows + rows_w))

# --- acceptance: a missing worktree is reported as gone, not an error
f_gone = flow("7-gone", 7, "ship", "done", hours_ago(2), worktree=TMP / "wt" / "does-not-exist")
try:
    rows_g = disk.report("alpha", [f_gone, f_two], NOW)
    err = ""
except Exception as exc:  # noqa: BLE001
    rows_g, err = [], "%s: %s" % (type(exc).__name__, exc)
rg = by_flow(rows_g, "7-gone") or {}
h.test_result("a missing worktree does not raise", err == "", err)
h.test_result("a missing worktree is reported as gone with suggestion 'gone'",
              rg.get("gone") is True and rg.get("suggestion") == "gone", str(rg))
h.test_result("a gone row has size_kb 0, no build dirs, and keeps its state",
              rg.get("size_kb") == 0 and rg.get("build_dirs") == {} and rg.get("status") == "done"
              and rg.get("stage") == "ship" and rg.get("issue") == 7, str(rg))
h.test_result("a gone flow does not hide the other rows",
              (by_flow(rows_g, "2-two") or {}).get("suggestion") == "remove", str(rows_g))

# --- scope: worktree path falls back to reader.worktree_path; no worktree means no row
wt_fb = make_wt("fallback", {"a.txt": 30 * KB})
fd = FlowDir.create("alpha", 8, "Fallback", TMP / "root")
fd.set_flow_state(FlowState(stage="plan", status="running"))
fd.set("worktree", str(wt_fb))
fd2 = FlowDir.create("alpha", 9, "No worktree", TMP / "root")
fd2.set_flow_state(FlowState(stage="plan", status="running"))
f_fb = flow(fd.name, 8, "plan", "running", hours_ago(1))
f_none = flow(fd2.name, 9, "plan", "running", hours_ago(1))
rows_fb = disk.report("alpha", [f_fb, f_none], NOW)
rfb = by_flow(rows_fb, fd.name) or {}
h.test_result("a flow without a worktree key uses the worktree recorded in state.json",
              rfb.get("worktree") == str(wt_fb) and 30 <= rfb.get("size_kb", 0) < 60, str(rfb))
h.test_result("a flow with no worktree anywhere gets no row",
              by_flow(rows_fb, fd2.name) is None and len(rows_fb) == 1, str(rows_fb))
h.test_result("an empty flow list gives an empty report", disk.report("alpha", [], NOW) == [])

# --- scope: cache for 10 minutes in <repo>/disk-cache.json
wt_c = make_wt("cached", {"a.txt": 50 * KB})
f_c = flow("10-c", 10, "implement", "running", hours_ago(1), worktree=wt_c)
cache_file = TMP / "tower" / "beta" / "disk-cache.json"
first = by_flow(disk.report("beta", [f_c], NOW), "10-c")
h.test_result("the first report writes $TOWER_HOME/<repo>/disk-cache.json",
              cache_file.is_file() and isinstance(json.loads(cache_file.read_text()), dict), str(cache_file))
(wt_c / "more.bin").write_bytes(b"y" * (400 * KB))
(wt_c / "node_modules").mkdir()
(wt_c / "node_modules" / "m").write_bytes(b"z" * (100 * KB))
within = by_flow(disk.report("beta", [f_c], NOW + timedelta(minutes=5)), "10-c")
h.test_result("within 10 minutes the cached size is reused",
              within["size_kb"] == first["size_kb"] and within["build_dirs"] == first["build_dirs"],
              "%s vs %s" % (within, first))
f_c2 = dict(f_c, status="done")
within2 = by_flow(disk.report("beta", [f_c2], NOW + timedelta(minutes=5)), "10-c")
h.test_result("state and suggestion are recomputed even when the size is cached",
              within2["suggestion"] == "remove" and within2["size_kb"] == first["size_kb"], str(within2))
after = by_flow(disk.report("beta", [f_c], NOW + timedelta(minutes=11)), "10-c")
h.test_result("after 10 minutes du runs again",
              after["size_kb"] >= first["size_kb"] + 450 and after["build_dirs"].get("node_modules", 0) >= 100,
              "%s vs %s" % (after, first))
h.test_result("the cache is per repo",
              not (TMP / "tower" / "alpha" / "disk-cache.json").exists()
              or "cached" not in (TMP / "tower" / "alpha" / "disk-cache.json").read_text())

# --- acceptance (behavioural): nothing is removed or changed in any worktree
disk.report("alpha", [f_one, f_two, f_gone, fw, fr], NOW + timedelta(hours=1))
h.test_result("every worktree file is still present and unchanged after reports",
              snapshot_tree(wt1) == before1 and snapshot_tree(wt2) == before2, "worktree contents changed")
h.test_result("a done flow's worktree still exists after a 'remove' suggestion", wt2.is_dir())

# --- F60: one du walk per worktree; concurrent reports share one measurement
import subprocess  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

wt_f = make_wt("f60", {"a.txt": 10 * KB, "node_modules/m": 30 * KB, "target/t": 20 * KB})
f_f60 = flow("60-f60", 60, "implement", "running", hours_ago(1), worktree=wt_f)
du_calls = []
_real_run = subprocess.run


def _spy_run(argv, *a, **k):
    du_calls.append(list(argv))
    time.sleep(0.2)  # long enough that a second, concurrent report would overlap
    return _real_run(argv, *a, **k)


disk.subprocess.run = _spy_run
try:
    results = []
    later = NOW + timedelta(days=3)
    workers = [threading.Thread(target=lambda: results.append(disk.report("alpha", [f_f60], later))) for _ in range(3)]
    for t in workers:
        t.start()
    for t in workers:
        t.join()
finally:
    disk.subprocess.run = _real_run
h.test_result("three concurrent cold reports run exactly one du walk (F60)", len(du_calls) == 1, repr(du_calls))
h.test_result("the walk is a single du -k -d 1 over the worktree",
              du_calls[:1] == [["du", "-k", "-d", "1", str(wt_f)]], repr(du_calls))
sizes = [(r[0]["size_kb"], r[0]["build_dirs"]) for r in results]
h.test_result("every concurrent report got the same sizes, build dirs included",
              len(results) == 3 and len(set(repr(x) for x in sizes)) == 1
              and 30 <= sizes[0][1].get("node_modules", 0) < 50 and 20 <= sizes[0][1].get("target", 0) < 40, repr(sizes))


def _fail_run(argv, *a, **k):
    return subprocess.CompletedProcess(argv, 1, stdout="", stderr="du: permission denied")


disk.subprocess.run = _fail_run
try:
    bad = disk.report("alpha", [f_f60], NOW + timedelta(days=4))[0]
finally:
    disk.subprocess.run = _real_run
h.test_result("a du that prints no total reports None sizes and a du_error",
              bad["size_kb"] is None and set(bad["build_dirs"].values()) == {None} and "permission denied" in bad.get("du_error", ""),
              repr(bad))

h.summarize_and_exit()
