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
own temp HOME, a ``_tempdirs.temp_dir`` folder, or a per-pid name instead. A suite that cannot meet this
goes in SERIAL_ONLY. Each suite is killed after SUITE_TIMEOUT_SECS and counted as a failure (exit 124).

TMPDIR: each suite's TMPDIR is ``<temp HOME>/t``. The folder is created before the suite starts and is
removed with the temp HOME after the suite ends, whether it passes, fails or times out. Entries left
there are printed per suite but do not fail it. Suites must create temp folders with
``tests/_tempdirs.temp_dir``, so that direct runs clean up too; tests/test_no_bare_mkdtemp.py enforces
this. On direct runs, folders left by a killed run are swept by the next run's import of the helper.
Known limits: a child started with a replaced env (``env={...}`` without TMPDIR) writes to the system
temp dir, and on macOS a bare shell ``mktemp -d`` may use the per-user Darwin temp dir instead of
TMPDIR, so shell snippets need their own ``trap``.

Suites are found in this file's own directory, and the Checkout line names the checkout a log came from.

Ordering: the pool starts the slowest suites first (longest-processing-time first), so a long suite never
starts last and leaves the other cores idle at the end. Durations come from the previous runs, kept in
``<git common dir>/claude-helpers-test-timings.json`` (shared by every worktree, never committed). A suite
with no recorded time starts first. A missing or unreadable file only loses the ordering.

Runtime: each suite's CPU seconds (user + system of the child and every descendant it waited for, read with
os.wait4 so pool threads never mix suites) are kept beside its wall seconds. The timings file's top level stays
{suite: wall seconds}, so old files load and old runners still order by it; it also holds a "cpu" map and a
"baselines" map, {main sha: {"suites": {suite: {"cpu", "wall"}}, "jobs", "recorded"}}, at most 5, newest kept.
Saves re-read and merge under a flock on ``<file>.flock``, so concurrent runs never drop each other's suites
(a runner from before this change still rewrites only the wall map). A baseline is recorded by a full, passing
run whose HEAD is the default branch tip (origin/HEAD, else origin/main, else main) with no edits to tracked
files. Every run ends with a Runtime block after the AGGREGATE SUMMARY: total CPU and its change from the newest
baseline that is an ancestor of HEAD (suites present in both only), wall and --jobs, the 8 largest CPU movers,
new suites, and the critical path (the 5 slowest suites by wall and the wall floor). A targeted run compares
only the suites it ran and says so. Inform only: no number fails the run.

Run with: python3 tests/run_all.py [suite ...]   (no suites: every tests/test_*.py)
"""

import argparse
import datetime
import json
import os
import shutil
import site
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import _tempdirs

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


AMBIENT_DROP = ("CLAUDE_CODE_SESSION_ID", "FLOW3_HOME", "TOWER_HOME", "CLAUDE_REPOS_ROOT", "FLOW3_ROLE")

SUITE_TMP_NAME = "t"

# Suites that left temp entries in the current run; reset by run_suites, printed in the AGGREGATE SUMMARY.
LEFTOVER_SUITES: list = []


def suite_tmpdir(tmp_home):
    """The suite's private TMPDIR, <tmp_home>/t, created if absent."""
    p = Path(tmp_home) / SUITE_TMP_NAME
    p.mkdir(exist_ok=True)
    return p


def suite_env(tmp_home):
    """Child environment: temp HOME, PYTHONUSERBASE pinned to the real user base, and the ambient
    CLAUDE_CODE_SESSION_ID dropped (a suite must not depend on, or write state for, the session
    that happens to be running it). FLOW3_HOME and TOWER_HOME are dropped too: they override the
    HOME-based default state roots (~/.claude/flow3 and ~/.claude/tower), so an ambient value would
    bypass the temp HOME, and flow3 and Tower state resolve under the temp HOME instead. CLAUDE_REPOS_ROOT
    is dropped so install.sh runs in suites never write Spotlight markers into, or report drift from, the
    real repos root. The ambient
    check-queue variables (CLAUDE_CHECK_*, including
    CLAUDE_CHECK_QUEUE_HELD) are dropped too: a machine-wide CLAUDE_CHECK_MAX_CONCURRENT, or the turn
    a merge gate holds while it runs this suite, would otherwise queue the suites' own checks and break
    their no-limit assertions. The check queue is then off in suites: CLAUDE_CHECK_MAX_CONCURRENT is
    forced to '0', and CLAUDE_CHECK_QUEUE_DIR and FLOW3_CONFIG_HOME point under tmp_home. A suite that
    tests the queue sets or deletes these variables itself. CLAUDE_TESTS_ISOLATED=1 marks the child
    as isolated, so the _test_harness re-run does not nest. TMPDIR is set to the suite's private
    <tmp_home>/t, which exists before the child starts."""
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
        # No suite holds the real machine awake; a suite that tests the hold sets this itself.
        "CLAUDE_CAFFEINATE": "0",
        # No model call when a flow stops; a suite that tests the stop card's model path sets this to "1" itself.
        "FLOW3_STOP_CARD": "0",
        "CLAUDE_CHECK_QUEUE_DIR": str(Path(tmp_home) / "check-queue"),
        "FLOW3_CONFIG_HOME": str(Path(tmp_home) / ".claude" / "claude-helpers"),
        "TMPDIR": str(suite_tmpdir(tmp_home)),
    }


def telemetry_leak(tmp_home):
    """Paths (relative to tmp_home) under <tmp_home>/.claude/telemetry/; empty if absent or empty."""
    root = Path(tmp_home) / ".claude" / "telemetry"
    if not root.exists():
        return []
    return sorted(str(p.relative_to(tmp_home)) for p in root.rglob("*") if p.is_file())


def temp_leftovers(tmp_home):
    """Sorted names of entries directly inside <tmp_home>/t; [] when that folder is absent."""
    root = Path(tmp_home) / SUITE_TMP_NAME
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir())


def _chmod_dir(p):
    """chmod p to 0700 when it is a real directory (never a symlink). Never raises."""
    try:
        if stat.S_ISDIR(os.lstat(p).st_mode):
            os.chmod(p, 0o700)
    except OSError:
        pass


def _reset_tree(root):
    """Make root and every real directory under it 0700, top-down, without following symlinks."""
    _chmod_dir(root)
    try:
        for dirpath, dirnames, _files in os.walk(root, followlinks=False):
            for d in dirnames:
                _chmod_dir(os.path.join(dirpath, d))
    except Exception:
        pass


def _fix_perms_and_retry(root):
    """rmtree onerror factory: reset permissions of the failed path and, when it is inside the temp HOME,
    of its parent. Never calls func again (fd-based rmtree passes os.open or os.scandir, which need
    arguments), never chmods above root, and never chmods through a symlink."""
    def _reset(func, path, _exc_info):
        _chmod_dir(path)
        if os.path.abspath(path) != root:
            _chmod_dir(os.path.dirname(path))
    return _reset


def _remove_home(path):
    """Remove path, retrying up to 3 times with permissions reset; True when it is gone. Never raises."""
    root = os.path.abspath(path)
    for attempt in range(3):
        try:
            shutil.rmtree(path, onerror=_fix_perms_and_retry(root))
        except Exception:
            pass
        if not os.path.lexists(path):
            return True
        _reset_tree(root)
        try:
            shutil.rmtree(path, onerror=_fix_perms_and_retry(root))
        except Exception:
            pass
        if not os.path.lexists(path):
            return True
        if attempt < 2:
            time.sleep(0.2)
    return not os.path.lexists(path)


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


def _read_all(stream, chunks):
    """Read stream to EOF into chunks (a list of bytes); never raises."""
    try:
        while True:
            chunk = os.read(stream.fileno(), 65536)
            if not chunk:
                return
            chunks.append(chunk)
    except (OSError, ValueError):
        return


def _wait_rusage(proc, deadline):
    """Reap proc with os.wait4 by deadline (time.monotonic); (exit code, cpu seconds), or None on timeout.

    wait4 reads the rusage of this child alone, including descendants it waited for; RUSAGE_CHILDREN
    deltas would mix the suites the threaded pool runs at the same time. proc.returncode is set, so
    Popen never tries to reap the child again."""
    while True:
        pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
        if pid == proc.pid:
            proc.returncode = os.waitstatus_to_exitcode(status)
            return proc.returncode, usage.ru_utime + usage.ru_stime
        if deadline is not None and time.monotonic() >= deadline:
            return None
        time.sleep(0.02)


def run_child(argv, env, timeout):
    """Run argv with stdin closed and stdout+stderr captured; return (rc, output bytes, cpu seconds, timed_out).

    Same behaviour as subprocess.run(..., timeout=timeout): output is read to EOF within the timeout, then
    the child is reaped; on timeout the child is killed and the output read so far is returned. cpu is
    the child's user + system time, with every descendant it waited for."""
    deadline = time.monotonic() + timeout
    proc = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    chunks: list = []
    reader = threading.Thread(target=_read_all, args=(proc.stdout, chunks), daemon=True)
    reader.start()
    reader.join(max(0.0, deadline - time.monotonic()))
    reaped = None if reader.is_alive() else _wait_rusage(proc, deadline)
    if reaped is None:
        try:
            proc.kill()
        except OSError:
            pass
        _rc, cpu = _wait_rusage(proc, None)
        return 124, b"".join(list(chunks)), cpu, True
    rc, cpu = reaped
    reader.join()
    try:
        proc.stdout.close()
    except OSError:
        pass
    return rc, b"".join(chunks), cpu, False


def _run_one(suite):
    """Run a single suite and return (suite, rc, stdout, leaked, elapsed, leftovers, cpu)."""
    start = time.monotonic()
    tmp_home = _tempdirs.temp_dir(prefix="run_all-")  # carries -tdp<pid>, so a killed runner's HOME is swept (#920)
    output = b""
    cpu = 0.0
    try:
        rc, output, cpu, timed_out = run_child([sys.executable, str(suite)], suite_env(tmp_home), SUITE_TIMEOUT_SECS)
        if timed_out:
            note = f"\n[runner] {Path(suite).name} timed out after {SUITE_TIMEOUT_SECS}s and was killed\n"
            output += note.encode("utf-8")
        leaked = telemetry_leak(tmp_home)
        leftovers = [] if rc == 124 else temp_leftovers(tmp_home)
    finally:
        if not _remove_home(tmp_home):
            output += f"\n[runner] could not remove {tmp_home}\n".encode("utf-8")
    return (suite, rc, output.decode("utf-8", "replace"), leaked, time.monotonic() - start, leftovers, cpu)


def _failed_run(suite, exc):
    """Result tuple for a suite whose runner raised instead of returning (counted as a failure)."""
    text = f"[runner] {Path(suite).name} did not complete: {type(exc).__name__}: {exc}\n"
    return (suite, 1, text, [], 0.0, [], 0.0)


def _report(result, index, total, timings, cpu_times=None):
    """Print one suite's block and return its failure label, or None when it passed.

    Records the suite's wall seconds in timings and its CPU seconds in cpu_times, when given."""
    suite, rc, stdout, leaked, elapsed, leftovers, cpu = result
    suite_name = Path(suite).name
    print(f"[{index}/{total}] {suite_name} finished (exit {rc})")
    print(f"\n{'#' * 70}\n# {suite_name}\n{'#' * 70}")
    print(stdout, end='')
    print(f"# {suite_name}: {elapsed:.1f}s, cpu {cpu:.1f}s (exit {rc})")
    if leftovers:
        LEFTOVER_SUITES.append(suite_name)
        print(f"⚠ {suite_name} left temp entries (removed by the runner; use tests/_tempdirs.temp_dir): "
              f"{', '.join(leftovers)}")

    if timings is not None:
        timings[suite_name] = elapsed
    if cpu_times is not None:
        cpu_times[suite_name] = cpu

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


def _read_store(path):
    """The raw timings file as a dict; {} when absent, unreadable or not an object."""
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _seconds_map(data):
    """{name: float} from a dict, keeping only str keys with number values."""
    if not isinstance(data, dict):
        return {}
    return {k: float(v) for k, v in data.items()
            if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)}


def _baselines_of(data):
    """The well-formed entries of the file's baselines map: {sha: {"suites", "jobs", "recorded"}}."""
    raw = data.get("baselines") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    out = {}
    for sha, entry in raw.items():
        if not (isinstance(sha, str) and isinstance(entry, dict) and isinstance(entry.get("suites"), dict)):
            continue
        suites = {}
        for name, row in entry["suites"].items():
            if isinstance(name, str) and isinstance(row, dict):
                nums = _seconds_map(row)
                if "cpu" in nums and "wall" in nums:
                    suites[name] = {"cpu": nums["cpu"], "wall": nums["wall"]}
        jobs = entry.get("jobs")
        recorded = entry.get("recorded")
        out[sha] = {"suites": suites, "jobs": jobs if isinstance(jobs, int) else None,
                    "recorded": recorded if isinstance(recorded, str) else ""}
    return out


def load_timings(path):
    """Recorded wall seconds per suite name (the top-level map, also the whole of an old-format file);
    {} when the file is absent or unreadable. The cpu and baselines maps are not suite names and are skipped."""
    return _seconds_map(_read_store(path))


def load_cpu(path):
    """Recorded CPU seconds per suite name; {} when absent."""
    return _seconds_map(_read_store(path).get("cpu"))


def load_baselines(path):
    """Stored main baselines, {sha: {"suites": {name: {"cpu", "wall"}}, "jobs", "recorded"}}; {} when absent."""
    return _baselines_of(_read_store(path))


MAX_BASELINES = 5


def _cap_baselines(baselines):
    """The MAX_BASELINES newest baselines by their recorded time."""
    newest = sorted(baselines.items(), key=lambda kv: kv[1].get("recorded") or "", reverse=True)
    return dict(newest[:MAX_BASELINES])


class _StoreLock:
    """An exclusive flock on <store>.flock, so concurrent saves from several worktrees read-merge-write in turn.

    Best effort: when the lock cannot be taken (no fcntl, unwritable dir) the save proceeds unlocked."""

    def __init__(self, path):
        self.path = path.with_name(path.name + ".flock")
        self.fd = None

    def __enter__(self):
        try:
            import fcntl
            self.fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        except (ImportError, OSError):
            if self.fd is not None:
                os.close(self.fd)
            self.fd = None
        return self

    def __exit__(self, *_exc):
        if self.fd is not None:
            os.close(self.fd)  # closing releases the flock
        return False


def save_timings(path, previous, measured, cpu=None, baseline=None):
    """Merge this run's measurements into the timings file and write it atomically; failures are ignored.

    Under a lock, the file is re-read and this run's suites are merged over what is there now (and over
    `previous`, what this run loaded at start), so a concurrent run's suites are never dropped. The top-level
    map stays {suite: wall seconds}, which old runners and the pool ordering read. `cpu` ({suite: seconds})
    merges into the "cpu" map. `baseline`, (sha, {"suites": ..., "jobs": n, "recorded": iso}), is stored under
    "baselines" (one per sha; at most MAX_BASELINES, newest kept)."""
    if path is None or not (measured or cpu or baseline):
        return
    try:
        with _StoreLock(path):
            current = _read_store(path)
            walls = dict(previous)
            walls.update(_seconds_map(current))
            walls.update({k: round(v, 1) for k, v in measured.items()})
            cpus = _seconds_map(current.get("cpu"))
            cpus.update({k: round(v, 1) for k, v in (cpu or {}).items()})
            baselines = _baselines_of(current)
            if baseline is not None:
                sha, entry = baseline
                baselines[sha] = entry
            merged = dict(walls)
            if cpus:
                merged["cpu"] = cpus
            if baselines:
                merged["baselines"] = _cap_baselines(baselines)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(merged, sort_keys=True))
            os.replace(tmp, path)
    except OSError:
        pass


def _git(args, cwd):
    """stdout of a git command, stripped, or None when it fails; never raises."""
    try:
        out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def head_sha(root):
    """The full HEAD sha of root's checkout, or None."""
    return _git(["rev-parse", "HEAD"], root) or None


def default_branch_tip(root):
    """The sha at the tip of the default branch: origin/HEAD's target, else origin/main, else main; or None."""
    for ref in ("refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/heads/main"):
        sha = _git(["rev-parse", "--verify", "--quiet", ref + "^{commit}"], root)
        if sha:
            return sha
    return None


def tree_clean(root):
    """True when root's tracked files have no uncommitted changes (untracked files are ignored)."""
    return _git(["status", "--porcelain", "--untracked-files=no"], root) == ""


def should_record_baseline(head, tip, targeted, passed, clean=True):
    """A baseline is recorded only on a full (untargeted), passing run whose HEAD is the default branch tip,
    with no uncommitted changes to tracked files (an edited tree at main's sha is not main)."""
    return bool(head) and head == tip and not targeted and passed and clean


def is_ancestor(root, sha, head):
    """True when sha is an ancestor of (or equal to) head; False on any git failure."""
    try:
        out = subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", sha, head],
                             capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0


def pick_baseline(baselines, ancestor):
    """The newest (by recorded time) baseline whose sha satisfies ancestor(sha); (sha, entry) or None."""
    for sha, entry in sorted(baselines.items(), key=lambda kv: kv[1].get("recorded") or "", reverse=True):
        if ancestor(sha):
            return sha, entry
    return None


TOP_MOVERS = 8
MAX_NEW_SUITES = 3
CRITICAL_PATH = 5
NO_BASELINE = "runtime: no baseline from main yet (run the full check on main once)"


def runtime_block(now, run_wall, jobs, baseline=None, targeted=None):
    """The Runtime block's lines; a pure function of its inputs.

    now: {suite: {"cpu": s, "wall": s}} for this run. run_wall: this run's wall seconds. baseline: (sha,
    entry) from pick_baseline, or None. targeted: (suites run, suites in tests/) for a filtered run, or None.
    The CPU change counts only suites present in both runs. Never prints a line a check-log parser reads as
    a failure (no leading cross mark, FAIL or ERROR)."""
    head = "Runtime" + (f" (targeted: {targeted[0]} of {targeted[1]} suites)" if targeted else "")
    lines = ["", "=" * 70, head, "=" * 70]
    total_cpu = sum(row["cpu"] for row in now.values())
    if baseline is None:
        lines.append(f"CPU total:   {total_cpu:.1f}s")
        lines.append(NO_BASELINE)
    else:
        sha, entry = baseline
        base = entry.get("suites") or {}
        both = sorted(set(now) & set(base))
        then = sum(base[n]["cpu"] for n in both)
        cur = sum(now[n]["cpu"] for n in both)
        delta = cur - then
        pct = f"{delta / then * 100:+.1f}%" if then > 0 else "n/a"
        lines.append(f"CPU total:   {total_cpu:.1f}s; vs main {sha[:7]}: {delta:+.1f}s ({pct}) "
                     f"over {len(both)} suites in both ({then:.1f}s -> {cur:.1f}s)")
    lines.append(f"Wall:        {run_wall:.1f}s (jobs {jobs})")
    if baseline is not None:
        movers = sorted(both, key=lambda n: (-abs(now[n]["cpu"] - base[n]["cpu"]), n))[:TOP_MOVERS]
        movers = [n for n in movers if round(now[n]["cpu"] - base[n]["cpu"], 1) != 0]
        if movers:
            lines.append("Largest CPU changes (main -> now):")
            for n in movers:
                d = now[n]["cpu"] - base[n]["cpu"]
                lines.append(f"  {d:+7.1f}s  {n} ({base[n]['cpu']:.1f}s -> {now[n]['cpu']:.1f}s)")
        new = sorted((n for n in now if n not in base), key=lambda n: (-now[n]["cpu"], n))
        if new:
            lines.append(f"New suites ({len(new)}):")
            for n in new[:MAX_NEW_SUITES]:
                lines.append(f"  {now[n]['cpu']:7.1f}s  {n}")
            if len(new) > MAX_NEW_SUITES:
                lines.append(f"  ... and {len(new) - MAX_NEW_SUITES} more")
    slow = sorted(now, key=lambda n: (-now[n]["wall"], n))[:CRITICAL_PATH]
    if slow:
        lines.append("Critical path (slowest by wall, share of this run's wall):")
        for n in slow:
            share = now[n]["wall"] / run_wall * 100 if run_wall > 0 else 0.0
            lines.append(f"  {now[n]['wall']:7.1f}s  {share:3.0f}%  {n}")
        top = slow[0]
        lines.append(f"wall floor: {top} {now[top]['wall']:.1f} s (the full run cannot finish faster than this)")
    return lines


def longest_first(suites, known):
    """Suites ordered slowest first by recorded seconds; unrecorded suites first, then by name."""
    return sorted(suites, key=lambda s: (Path(s).name in known, -known.get(Path(s).name, 0.0), Path(s).name))


def run_suites(suites, jobs=1, timings=None, known=None, cpu_times=None):
    """Run each suite under its own temp HOME; return the sorted list of failure labels.

    Parallel suites are reported as each one finishes (streamed, in completion order). All reporting
    happens in this thread, so no lock is needed. SERIAL_ONLY suites run after the pool, one at a time."""
    LEFTOVER_SUITES.clear()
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
        failure = _report(result, done, total, timings, cpu_times)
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
          "telemetry writes under it fail the run. Each suite's TMPDIR is private and removed after "
          "the suite ends.")
    checkout = checkout_line(TESTS_DIR.parent)
    print(checkout)

    timings = {}
    cpu_times = {}
    store = timings_path()
    known = load_timings(store)
    started = time.monotonic()
    failures = run_suites(suites, jobs=args.jobs, timings=timings, known=known, cpu_times=cpu_times)
    wall = time.monotonic() - started

    root = TESTS_DIR.parent
    all_suites = len(list(TESTS_DIR.glob("test_*.py")))
    targeted = (len(suites), all_suites) if args.suites else None
    head = head_sha(root)
    record = None
    if should_record_baseline(head, default_branch_tip(root), targeted, not failures, tree_clean(root)):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        record = (head, {"suites": {n: {"cpu": round(cpu_times[n], 1), "wall": round(timings[n], 1)}
                                    for n in timings if n in cpu_times},
                         "jobs": args.jobs, "recorded": now})
    baselines = load_baselines(store)
    save_timings(store, known, timings, cpu=cpu_times, baseline=record)
    baseline = pick_baseline(baselines, lambda sha: bool(head) and is_ancestor(root, sha, head))
    this_run = {n: {"cpu": cpu_times.get(n, 0.0), "wall": w} for n, w in timings.items()}

    print(f"\n{'=' * 70}\nAGGREGATE SUMMARY\n{'=' * 70}")
    print(checkout)
    print(f"Suites run:    {len(suites)}")
    print(f"Wall clock:    {wall:.1f}s (jobs {args.jobs})")
    print(f"Suites failed: {len(failures)}")
    for name in failures:
        print(f"  ✗ {name}")
    if LEFTOVER_SUITES:
        print(f"⚠ Suites that left temp entries: {', '.join(sorted(LEFTOVER_SUITES))}")
    if not failures:
        print("✓ All suites PASSED")
    for line in runtime_block(this_run, wall, args.jobs, baseline, targeted):
        print(line)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
