#!/usr/bin/env python3
"""tests/run_all.py: per-suite CPU, the timings store with main baselines, and the Runtime block.

CPU is measured on a few tiny real child processes; everything else runs in-process on synthetic data.

Run with: python3 tests/test_run_all.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402

import contextlib  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402

import _tempdirs  # noqa: E402
import run_all  # noqa: E402
from scripts.flow3 import checks as flow3_checks  # noqa: E402

h = Harness("run_all runtime")

BUSY = ("import time\n"
        "t = time.process_time()\n"
        "while time.process_time() - t < 0.5:\n"
        "    pass\n")
SLEEP = "import time\ntime.sleep(0.4)\n"
PARENT = ("import subprocess, sys\n"
          "subprocess.run([sys.executable, sys.argv[1]], check=True)\n")


def _script(tmp, name, body):
    path = Path(tmp) / name
    path.write_text(body)
    return str(path)


# --- CPU per child (real processes) ---
tmp = _tempdirs.temp_dir(prefix="run_all_cpu-")
env = dict(os.environ)
busy = _script(tmp, "busy.py", BUSY)
start = run_all.time.monotonic()
rc, _out, cpu, timed_out = run_all.run_child([sys.executable, busy], env, 60)
wall = run_all.time.monotonic() - start
h.test_result("a busy child's CPU is near its wall time", rc == 0 and not timed_out and 0.45 <= cpu <= wall + 0.1,
              f"rc {rc} cpu {cpu:.2f} wall {wall:.2f}")

rc, _out, cpu, _t = run_all.run_child([sys.executable, _script(tmp, "sleep.py", SLEEP)], env, 60)
h.test_result("a sleeping child's CPU is near zero", rc == 0 and cpu < 0.25, f"rc {rc} cpu {cpu:.2f}")

rc, _out, cpu, _t = run_all.run_child([sys.executable, _script(tmp, "parent.py", PARENT), busy], env, 60)
h.test_result("CPU of a grandchild the child waited for is counted", rc == 0 and cpu >= 0.45, f"rc {rc} cpu {cpu:.2f}")

rc, out, _cpu, _t = run_all.run_child([sys.executable, "-c", "print('hi'); raise SystemExit(3)"], env, 60)
h.test_result("exit code and output are passed through", rc == 3 and out == b"hi\n", f"rc {rc} out {out!r}")

slow = "import sys, time\nprint('started', flush=True)\ntime.sleep(30)\n"
rc, out, _cpu, timed_out = run_all.run_child([sys.executable, _script(tmp, "slow.py", slow)], env, 5.0)
h.test_result("a child past its timeout is killed: exit 124, output so far kept",
              rc == 124 and timed_out and b"started" in out, f"rc {rc} out {out!r}")

suite = _script(tmp, "test_fake_busy.py", BUSY)
result = run_all._run_one(suite)
h.test_result("_run_one returns the suite's CPU as the seventh field",
              len(result) == 7 and result[1] == 0 and result[6] >= 0.45, repr(result[:2] + result[4:]))
timings, cpus = {}, {}
with contextlib.redirect_stdout(io.StringIO()):  # the fake suite's block would read as a nested run
    run_all._report(result, 1, 1, timings, cpus)
h.test_result("_report records wall and CPU per suite",
              set(timings) == {"test_fake_busy.py"} and cpus["test_fake_busy.py"] == result[6])
h.test_result("a failed-run tuple has the same shape", len(run_all._failed_run(suite, ValueError("x"))) == 7)

# --- the timings store ---
store = Path(tmp) / run_all.TIMINGS_FILE_NAME
store.write_text(json.dumps({"test_b.py": 5.0, "test_c.py": 90.0}))
known = run_all.load_timings(store)
order = [Path(s).name for s in run_all.longest_first(["test_b.py", "test_c.py", "test_new.py"], known)]
h.test_result("an old-format file loads and orders the pool", order == ["test_new.py", "test_c.py", "test_b.py"], str(order))

base_entry = {"suites": {"test_b.py": {"cpu": 4.0, "wall": 5.0}}, "jobs": 4, "recorded": "2026-12-01T00:00:00+00:00"}
run_all.save_timings(store, known, {"test_b.py": 6.0}, cpu={"test_b.py": 5.5}, baseline=("a" * 40, base_entry))
saved = json.loads(store.read_text())
h.test_result("a save keeps the top-level wall map and adds cpu and baselines",
              saved.get("test_b.py") == 6.0 and saved.get("test_c.py") == 90.0
              and saved.get("cpu") == {"test_b.py": 5.5} and list(saved.get("baselines", {})) == ["a" * 40], str(saved))
h.test_result("a new-format file still orders the pool from wall times only",
              run_all.load_timings(store) == {"test_b.py": 6.0, "test_c.py": 90.0}, str(run_all.load_timings(store)))
h.test_result("cpu and baselines load back", run_all.load_cpu(store) == {"test_b.py": 5.5}
              and run_all.load_baselines(store)["a" * 40]["suites"] == base_entry["suites"])

run_all.save_timings(store, {}, {"test_d.py": 1.0})
h.test_result("a save without a baseline keeps the stored baselines and cpu",
              "a" * 40 in run_all.load_baselines(store) and run_all.load_cpu(store) == {"test_b.py": 5.5})

for i in range(7):
    entry = {"suites": {}, "jobs": 1, "recorded": f"2026-12-0{i + 2}T00:00:00+00:00"}
    run_all.save_timings(store, {}, {}, baseline=(f"{i:040d}", entry))
kept = sorted(run_all.load_baselines(store))
h.test_result("at most 5 baselines are kept, the newest", kept == [f"{i:040d}" for i in range(2, 7)], str(kept))

conc = Path(tmp) / "concurrent.json"
barrier = threading.Barrier(2)


def _saver(tag):
    barrier.wait()
    for i in range(25):
        run_all.save_timings(conc, {}, {f"test_{tag}_{i}.py": 1.0}, cpu={f"test_{tag}_{i}.py": 0.5})


threads = [threading.Thread(target=_saver, args=(t,)) for t in ("x", "y")]
for t in threads:
    t.start()
for t in threads:
    t.join()
walls = run_all.load_timings(conc)
cpu_saved = run_all.load_cpu(conc)
h.test_result("two concurrent savers keep both runs' suites",
              len(walls) == 50 and len(cpu_saved) == 50, f"{len(walls)} walls, {len(cpu_saved)} cpu")
h.test_result("concurrent saves leave no temp file", not [p for p in Path(tmp).iterdir() if p.suffix == ".tmp"])

# --- when to record a baseline ---
sha = "f" * 40
h.test_result("a baseline is recorded on a full passing clean run at the default branch tip",
              run_all.should_record_baseline(sha, sha, None, True, True))
h.test_result("no baseline off the tip, on a targeted run, on a failed run, or on an edited tree",
              not any([run_all.should_record_baseline(sha, "e" * 40, None, True, True),
                       run_all.should_record_baseline(sha, sha, (3, 500), True, True),
                       run_all.should_record_baseline(sha, sha, None, False, True),
                       run_all.should_record_baseline(sha, sha, None, True, False),
                       run_all.should_record_baseline(None, None, None, True, True)]))

# --- picking a baseline ---
repo = Path(tmp) / "repo"
repo.mkdir()
git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
subprocess.run(git + ["init", "-q"], check=True)
subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "one"], check=True)
first = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "two"], check=True)
second = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
h.test_result("is_ancestor: an older commit is an ancestor of HEAD, not the reverse",
              run_all.is_ancestor(repo, first, second) and not run_all.is_ancestor(repo, second, first)
              and not run_all.is_ancestor(repo, "0" * 40, second))

baselines = {"old": {"suites": {}, "recorded": "2026-12-01"}, "new": {"suites": {}, "recorded": "2026-12-05"},
             "other": {"suites": {}, "recorded": "2026-12-09"}}
picked = run_all.pick_baseline(baselines, lambda s: s in {"old", "new"})
h.test_result("the newest ancestor baseline is picked", picked is not None and picked[0] == "new", str(picked))
h.test_result("no ancestor baseline picks none", run_all.pick_baseline(baselines, lambda s: False) is None)

# --- the Runtime block (pure) ---
now = {"test_a.py": {"cpu": 30.0, "wall": 40.0}, "test_b.py": {"cpu": 10.0, "wall": 12.0},
       "test_c.py": {"cpu": 5.0, "wall": 100.0}, "test_new.py": {"cpu": 7.0, "wall": 8.0}}
lines = run_all.runtime_block(now, 200.0, 8)
text = "\n".join(lines)
h.test_result("with no baseline: the no-baseline line, totals and critical path still print",
              run_all.NO_BASELINE in lines and "CPU total:   52.0s" in text and "Wall:        200.0s (jobs 8)" in text
              and "Critical path" in text, text)
floor = [ln for ln in lines if ln.startswith("wall floor:")]
h.test_result("the wall-floor line names the slowest suite by wall",
              floor == ["wall floor: test_c.py 100.0 s (the full run cannot finish faster than this)"], str(floor))
h.test_result("critical path shows each suite's share of this run's wall", "  100.0s   50%  test_c.py" in text, text)

base = ("abcdef1234" + "0" * 30, {"suites": {"test_a.py": {"cpu": 20.0, "wall": 30.0},
                                              "test_b.py": {"cpu": 12.0, "wall": 14.0},
                                              "test_c.py": {"cpu": 5.0, "wall": 90.0},
                                              "test_gone.py": {"cpu": 99.0, "wall": 99.0}}})
lines = run_all.runtime_block(now, 200.0, 8, base)
text = "\n".join(lines)
h.test_result("the change counts only suites in both runs (37.0s -> 45.0s, +8.0s, +21.6%)",
              "vs main abcdef1: +8.0s (+21.6%) over 3 suites in both (37.0s -> 45.0s)" in text, text)
movers = [ln.split()[1] for ln in lines[lines.index("Largest CPU changes (main -> now):") + 1:]
          if ln.startswith("  ") and "->" in ln]
h.test_result("top movers are ordered by absolute CPU change and skip unchanged suites",
              movers == ["test_a.py", "test_b.py"], str(movers))
h.test_result("a mover line shows main -> now", "   +10.0s  test_a.py (20.0s -> 30.0s)" in text, text)
h.test_result("new suites are listed with their CPU", "New suites (1):" in text and "      7.0s  test_new.py" in text, text)
h.test_result("no-baseline line is absent when a baseline exists", run_all.NO_BASELINE not in lines)

lines = run_all.runtime_block(now, 200.0, 8, base, targeted=(4, 560))
h.test_result("a targeted run says so in the header", "Runtime (targeted: 4 of 560 suites)" in lines, str(lines[:4]))
many = {f"test_{i:02d}.py": {"cpu": float(i), "wall": float(i)} for i in range(30)}
lines = run_all.runtime_block(many, 100.0, 4, ("b" * 40, {"suites": {}}))
h.test_result("the block stays short (new suites capped)", len(lines) <= 25 and "  ... and 27 more" in lines, str(len(lines)))
h.test_result("no Runtime line reads as a failure to the check-log parsers",
              not any(flow3_checks.FAILED_TEST.search(ln) for ln in lines + run_all.runtime_block(now, 200.0, 8, base)))

h.summarize_and_exit()
