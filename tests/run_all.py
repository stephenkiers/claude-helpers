#!/usr/bin/env python3
"""Aggregate runner: run every tests/test_*.py and report one combined result.

Each suite drives the shared Harness, which calls sys.exit() at the end — so the suites cannot be
imported into a single process. Run them as subprocesses instead. A fork inherits coverage for free:
every new test_*.py must ``import _test_harness`` at module top, before anything that touches HOME, the
environment or the filesystem; tests/test_suites_import_harness.py enforces that only imports, a docstring,
sys.path setup and path constants precede it, and does not check what those imports do.

Every suite runs under its own temporary HOME (with PYTHONUSERBASE pinned to the real user base so
user site-packages still resolve). After each suite the runner checks that nothing was written under
``<tmp HOME>/.claude/telemetry/``; a suite that does so fails the run, by name (#280). If a suite
fails only here, suspect that it needs the real installed ``~/.claude`` (symlinks, ~/.gitconfig).

The check queue is off in suites: each child gets CLAUDE_CHECK_MAX_CONCURRENT=0 (overwriting any
ambient value in the developer's shell), CLAUDE_CHECK_QUEUE_DIR and FLOW3_CONFIG_HOME under its temp
HOME, and no CLAUDE_CHECK_QUEUE_HELD. A suite that tests the queue sets or deletes these itself.

Direct runs are isolated too: starting any tests/test_*.py file directly re-runs it as a child under
suite_env(tmp) (see _test_harness), so it gets the same temp HOME and queue settings. Children that
replace their environment (e.g. ``env={}``) must still carry HOME, or a ``# keeps-home`` pragma.
tests/test_child_env_keeps_home.py checks dict-literal and keyword-only ``dict(...)`` ``env=`` arguments,
including names bound to them in enclosing scopes. Envs built by helpers, comprehensions, ``pop`` or
positional passing are not checked and remain the author's responsibility.

Concurrency: suites run in parallel (``--jobs``, default: CPU count) except those in SERIAL_ONLY,
which run alone after the pool. Waits on real child processes are fine in the pool when they wait on
events with generous deadlines. Parallel-safe invariant: a suite must not read, clear, or
assert on a fixed path shared with other suites (the system temp dir, a fixed name under it). Use its
own temp HOME, a ``mkdtemp`` name, or a per-pid name instead. A suite that cannot meet this goes in
SERIAL_ONLY. Each suite is killed after SUITE_TIMEOUT_SECS and counted as a failure (exit 124).

Suites are found in this file's own directory, and the Checkout line names the checkout a log came from.

Ordering: the pool starts the slowest suites first (longest-processing-time first), so a long suite never
starts last and leaves the other cores idle at the end. Durations come from the previous runs, kept in
``<git common dir>/claude-helpers-test-timings.json`` (shared by every worktree, never committed). A suite
with no recorded time starts first. A missing or unreadable file only loses the ordering.

Run with: python3 tests/run_all.py [suite ...]   (no suites: every tests/test_*.py)
"""

import argparse
import json
import os
import site
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent

# Computed once in the parent, before any HOME override.
REAL_USER_BASE = os.environ.get("PYTHONUSERBASE") or site.getuserbase()

# Suites here run alone after the pool: for any suite that shares a fixed path or has an assert that cannot
# tolerate a loaded pool. Waiting on real child processes is fine in the pool; test_fleet, test_flow3_fleet and
# test_flow3_slot_priority[_extra] left this set after their sleeps became event waits (#796).
# test_run_all_worktree_isolation.py stays serial by human decision (#759).
SERIAL_ONLY = frozenset({"test_run_all_worktree_isolation.py"})

# A suite that runs longer than this is killed and counted as a failure (exit 124).
SUITE_TIMEOUT_SECS = 900


AMBIENT_DROP = ("CLAUDE_CODE_SESSION_ID", "FLOW3_HOME", "TOWER_HOME")


def suite_env(tmp_home):
    """Child environment: temp HOME, PYTHONUSERBASE pinned to the real user base, and the ambient
    CLAUDE_CODE_SESSION_ID dropped (a suite must not depend on, or write state for, the session
    that happens to be running it). FLOW3_HOME and TOWER_HOME are dropped too: they override the
    HOME-based default state roots (~/.claude/flow3 and ~/.claude/tower), so an ambient value would
    bypass the temp HOME, and flow3 and Tower state resolve under the temp HOME instead. The ambient
    check-queue variables (CLAUDE_CHECK_*, including
    CLAUDE_CHECK_QUEUE_HELD) are dropped too: a machine-wide CLAUDE_CHECK_MAX_CONCURRENT, or the turn
    a merge gate holds while it runs this suite, would otherwise queue the suites' own checks and break
    their no-limit assertions. The check queue is then off in suites: CLAUDE_CHECK_MAX_CONCURRENT is
    forced to '0', and CLAUDE_CHECK_QUEUE_DIR and FLOW3_CONFIG_HOME point under tmp_home. A suite that
    tests the queue sets or deletes these variables itself. CLAUDE_TESTS_ISOLATED=1 marks the child
    as isolated, so the _test_harness re-run does not nest."""
    env = {k: v for k, v in os.environ.items()
           if k not in AMBIENT_DROP and not k.startswith("CLAUDE_CHECK_")}
    # Suites run in parallel, so scripts' short git timeouts are raised (load, not a hang, is the
    # usual cause of a slow git call here). A suite that sets its own value keeps it.
    for key in ("FLOW_VERIFY_GIT_TIMEOUT_SECS", "PRECEDENT_DIGEST_GIT_TIMEOUT_SECS"):
        env.setdefault(key, "60")
    return {
        **env,
        "HOME": str(tmp_home),
        "PYTHONUSERBASE": REAL_USER_BASE,
        # Marks the child as already isolated, so the _test_harness re-run does not nest.
        "CLAUDE_TESTS_ISOLATED": "1",
        # Queue off in suites; forced, so an ambient shell value cannot leak in.
        "CLAUDE_CHECK_MAX_CONCURRENT": "0",
        "CLAUDE_CHECK_QUEUE_DIR": str(Path(tmp_home) / "check-queue"),
        "FLOW3_CONFIG_HOME": str(Path(tmp_home) / ".claude" / "claude-helpers"),
    }


def telemetry_leak(tmp_home):
    """Paths (relative to tmp_home) under <tmp_home>/.claude/telemetry/; empty if absent or empty."""
    root = Path(tmp_home) / ".claude" / "telemetry"
    if not root.exists():
        return []
    return sorted(str(p.relative_to(tmp_home)) for p in root.rglob("*") if p.is_file())


def checkout_line(root: Path) -> str:
    """One line naming the git checkout a run came from; never raises.

    ``Checkout: <toplevel> (HEAD <sha>)`` when git answers, else ``Checkout: <root> (HEAD unknown)``."""
    fallback = f"Checkout: {root} (HEAD unknown)"
    try:
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
        sha = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        if top.returncode != 0 or sha.returncode != 0:
            return fallback
        toplevel = top.stdout.strip()
        short = sha.stdout.strip()
        if not toplevel or not short:
            return fallback
        return f"Checkout: {toplevel} (HEAD {short})"
    except Exception:  # git missing, timeout, OSError: report, never raise
        return fallback


def _run_one(suite):
    """Run a single suite and return (suite, rc, stdout, leaked, elapsed)."""
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp_home:
        try:
            result = subprocess.run(
                [sys.executable, str(suite)],
                env=suite_env(tmp_home),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=SUITE_TIMEOUT_SECS,
            )
            rc, output = result.returncode, result.stdout or b""
        except subprocess.TimeoutExpired as exc:
            rc = 124
            note = f"\n[runner] {Path(suite).name} timed out after {SUITE_TIMEOUT_SECS}s and was killed\n"
            output = (exc.stdout or b"") + note.encode("utf-8")
        leaked = telemetry_leak(tmp_home)
    return (suite, rc, output.decode("utf-8", "replace"), leaked, time.monotonic() - start)


def _failed_run(suite, exc):
    """Result tuple for a suite whose runner raised instead of returning (counted as a failure)."""
    text = f"[runner] {Path(suite).name} did not complete: {type(exc).__name__}: {exc}\n"
    return (suite, 1, text, [], 0.0)


def _report(result, index, total, timings):
    """Print one suite's block and return its failure label, or None when it passed."""
    suite, rc, stdout, leaked, elapsed = result
    suite_name = Path(suite).name
    print(f"[{index}/{total}] {suite_name} finished (exit {rc})")
    print(f"\n{'#' * 70}\n# {suite_name}\n{'#' * 70}")
    print(stdout, end='')
    print(f"# {suite_name}: {elapsed:.1f}s (exit {rc})")

    if timings is not None:
        timings[suite_name] = elapsed

    if leaked:
        detail = f"leaked telemetry: {', '.join(leaked)}"
        if rc != 0:
            detail += f"; exit {rc}"
        print(f"✗ {suite_name} wrote under the real-telemetry path: {', '.join(leaked)}"
              + (f" (exit {rc})" if rc != 0 else ""))
        return f"{suite_name} ({detail})"
    if rc != 0:
        return suite_name
    return None


TIMINGS_FILE_NAME = "claude-helpers-test-timings.json"


def timings_path():
    """The shared timings file in this checkout's git common dir, or None outside a git checkout."""
    try:
        out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             cwd=str(TESTS_DIR), capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    return Path(out.stdout.strip()) / TIMINGS_FILE_NAME


def load_timings(path):
    """Recorded seconds per suite name; {} when the file is absent or unreadable."""
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: float(v) for k, v in data.items() if isinstance(k, str) and isinstance(v, (int, float))}


def save_timings(path, previous, measured):
    """Merge this run's measurements over the previous ones and write atomically; failures are ignored."""
    if path is None or not measured:
        return
    merged = dict(previous)
    merged.update({k: round(v, 1) for k, v in measured.items()})
    try:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(merged, sort_keys=True))
        os.replace(tmp, path)
    except OSError:
        pass


def longest_first(suites, known):
    """Suites ordered slowest first by recorded seconds; unrecorded suites first, then by name."""
    return sorted(suites, key=lambda s: (Path(s).name in known, -known.get(Path(s).name, 0.0), Path(s).name))


def run_suites(suites, jobs=1, timings=None, known=None):
    """Run each suite under its own temp HOME; return the sorted list of failure labels.

    Parallel suites are reported as each one finishes (streamed, in completion order). All reporting
    happens in this thread, so no lock is needed. SERIAL_ONLY suites run after the pool, one at a time."""
    parallel = [s for s in suites if Path(s).name not in SERIAL_ONLY]
    if known is not None:
        parallel = longest_first(parallel, known)
    serial = [s for s in suites if Path(s).name in SERIAL_ONLY]
    total = len(suites)
    done = 0
    failures = []

    def finish(result):
        nonlocal done
        done += 1
        failure = _report(result, done, total, timings)
        if failure:
            failures.append(failure)

    if parallel:
        with ThreadPoolExecutor(max_workers=max(1, jobs)) as executor:
            futures = {executor.submit(_run_one, suite): suite for suite in parallel}
            for future in as_completed(futures):
                try:
                    result = future.result()
                except Exception as exc:  # one broken suite must not abort the whole run
                    result = _failed_run(futures[future], exc)
                finish(result)

    for suite in serial:
        try:
            result = _run_one(suite)
        except Exception as exc:
            result = _failed_run(suite, exc)
        finish(result)

    return sorted(failures)


def main():
    parser = argparse.ArgumentParser(description="Run all test suites")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1,
                        help="Number of parallel jobs (default: CPU count)")
    parser.add_argument("suites", nargs="*",
                        help="suite names or paths under tests/ (default: every tests/test_*.py)")
    args = parser.parse_args()

    if args.jobs < 1:
        parser.error("--jobs must be at least 1")

    if args.suites:
        suites = []
        for name in args.suites:
            path = TESTS_DIR / Path(name).name
            if not (path.name.startswith("test_") and path.suffix == ".py" and path.is_file()):
                parser.error(f"no such suite: {name}")
            suites.append(path)
        suites = sorted(set(suites))
    else:
        suites = sorted(TESTS_DIR.glob("test_*.py"))
    if not suites:
        print("No test_*.py suites found.")
        return 1

    print("Note: each suite runs under a temporary HOME (PYTHONUSERBASE pinned); "
          "telemetry writes under it fail the run.")
    checkout = checkout_line(TESTS_DIR.parent)
    print(checkout)

    timings = {}
    store = timings_path()
    known = load_timings(store)
    started = time.monotonic()
    failures = run_suites(suites, jobs=args.jobs, timings=timings, known=known)
    wall = time.monotonic() - started
    save_timings(store, known, timings)

    print(f"\n{'=' * 70}\nSLOWEST 15 SUITES\n{'=' * 70}")
    sorted_timings = sorted(timings.items(), key=lambda x: x[1], reverse=True)[:15]
    for name, secs in sorted_timings:
        print(f"  {secs:7.1f}s  {name}")

    print(f"\n{'=' * 70}\nAGGREGATE SUMMARY\n{'=' * 70}")
    print(checkout)
    print(f"Suites run:    {len(suites)}")
    print(f"Wall clock:    {wall:.1f}s (jobs {args.jobs})")
    print(f"Suites failed: {len(failures)}")
    for name in failures:
        print(f"  ✗ {name}")
    if not failures:
        print("✓ All suites PASSED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
