#!/usr/bin/env python3
"""
Unattended sequential benchmark runner for /implement-with-haiku.

Each run executes `claude -p "/implement-with-haiku <plan>"` in a fresh
worktree on its own throwaway branch at the fixture's base SHA, times it with a monotonic clock
(wall_seconds, the total), and reads per-stage timing from the telemetry
events appended during the run. Two runs per side (before/after).

The "before" batch must run at a SHA that contains this PR's stage markers,
so "before" means "before the optimizations", not "before the PR".
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

try:
    import fcntl
except ImportError:  # non-POSIX: fall back to O_EXCL in bench_lock
    fcntl = None  # type: ignore[assignment]

SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")

# Metric keys named in proposals.json 'stages' that are not stage names.
METRIC_NAMES = frozenset({"ledger_calls_seconds", "serial_test_loop_seconds", "judge_opus_count"})

COMMAND_NAME = "implement-with-haiku"

# Flags passed to every `claude -p` call; recorded verbatim in each run record.
CLAUDE_FLAGS = ("--output-format", "json", "--permission-mode", "bypassPermissions")

SWEPT_REASON = "swept/interrupted stage"

# The command's final message may carry a receipt-style `UNITS: <n>` line.
UNITS_LINE = re.compile(r"^UNITS:\s*(\d+)\s*$", re.MULTILINE)
ROUND1_UNITS_LINE = re.compile(r"Round 1 \(implement\):[^\n\[]*\[(\d+) units?\b")
SUMMARY_UNITS_LINE = re.compile(r"^\s*Units:\s*(\d+)\b", re.MULTILINE)


def default_fixture_dir() -> Path:
    """Return the benchmark fixture directory, resolved relative to this script."""
    return Path(__file__).resolve().parent.parent / "benchmarks" / "implement-with-haiku"


def default_proposals_path() -> Path:
    """Return the default proposals.json location (inside the fixture directory)."""
    return default_fixture_dir() / "proposals.json"


def is_sha(value: Any) -> bool:
    """Return True if value is exactly 40 lowercase hex characters."""
    return isinstance(value, str) and SHA_PATTERN.match(value) is not None


def is_int(value: Any) -> bool:
    """Return True for ints, rejecting bool (a subclass of int)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _git_ok(repo: Path, args: List[str]) -> bool:
    """Run a git command in repo with an argument list; True if it exits 0."""
    result = subprocess.run(
        ["git", "-C", str(repo)] + args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def verify_fixture(fixture_dir: Path, repo: Path) -> Dict[str, Any]:
    """Verify fixture.json and plan.md, return fixture dict.

    Raises ValueError with substrings:
    - "plan_sha256 mismatch" if plan.md SHA256 doesn't match
    - "base_sha not found" if base_sha cannot be resolved in git
    - "base_sha is not a 40-character SHA" if base_sha is malformed
    """
    fixture_path = fixture_dir / "fixture.json"
    plan_path = fixture_dir / "plan.md"

    if not fixture_path.exists():
        raise ValueError(f"fixture.json not found at {fixture_path}")

    with open(fixture_path) as f:
        fixture = json.load(f)

    if not isinstance(fixture, dict):
        raise ValueError("fixture.json must contain a JSON object")

    # Verify required keys
    for key in ("fixture_version", "base_sha", "plan_sha256", "expected_units", "target_config"):
        if key not in fixture:
            raise ValueError(f"fixture.json missing required key: {key}")

    target_config = fixture["target_config"]
    if not (
        isinstance(target_config, dict)
        and isinstance(target_config.get("repo_cache"), dict)
        and isinstance(target_config.get("project_yaml"), str)
    ):
        raise ValueError("fixture.json target_config needs a repo_cache object and a project_yaml string")

    # Verify plan.md exists and matches SHA256
    if not plan_path.exists():
        raise ValueError(f"plan.md not found at {plan_path}")

    with open(plan_path, "rb") as f:
        plan_bytes = f.read()

    actual_sha = hashlib.sha256(plan_bytes).hexdigest()
    expected_sha = fixture.get("plan_sha256", "")

    if actual_sha != expected_sha:
        raise ValueError(
            f"plan_sha256 mismatch: expected {expected_sha}, got {actual_sha}"
        )

    # Verify base_sha is a full SHA and resolves in git
    base_sha = fixture["base_sha"]
    if not is_sha(base_sha):
        raise ValueError(f"base_sha is not a 40-character SHA: {base_sha!r}")

    if not _git_ok(repo, ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{base_sha}^{{commit}}"]):
        raise ValueError(
            f"base_sha not found: {base_sha} does not resolve in git"
        )

    return fixture


def check_preconditions(
    fixture_dir: Path,
    repo: Path,
    batch: str,
    tooling_sha: str,
) -> None:
    """Check preconditions that do not need the benchmark lock: proposals.json.

    The caller holds the benchmark lock (see bench_lock) around this check.

    Raises ValueError with substrings:
    - "proposals.json" if proposals.json is missing or not committed
    - "tooling_sha" if tooling_sha is not a 40-character SHA
    """
    if not is_sha(tooling_sha):
        raise ValueError(f"tooling_sha is not a 40-character SHA: {tooling_sha!r}")

    proposals_path = fixture_dir / "proposals.json"
    suffix = " for 'before' batch" if batch == "before" else ""

    if not proposals_path.exists():
        raise ValueError(f"proposals.json not found{suffix}")

    # Committed-ness is checked against the git repo that holds the fixture
    if not _git_ok(fixture_dir, ["ls-files", "--error-unmatch", "--", proposals_path.name]):
        raise ValueError(f"proposals.json not committed{suffix}")


def _open_flocked(lock_path: Path) -> int:
    """Open lock_path and take LOCK_EX|LOCK_NB on it; return the locked fd.

    The kernel drops the lock when the owning process dies, so a SIGKILL or
    power loss cannot leave a stale lock. If the lock file was unlinked by its
    previous holder between our open and our flock, the fd is for a dead inode;
    that case is detected by comparing inodes and retried on the new file.
    Raises ValueError if another run holds the lock.
    """
    assert fcntl is not None
    while True:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise ValueError(f"Another bench run is in progress (lock held: {lock_path})")
        try:
            same_file = os.fstat(fd).st_ino == os.stat(str(lock_path)).st_ino
        except FileNotFoundError:
            same_file = False
        if same_file:
            return fd
        os.close(fd)


@contextmanager
def bench_lock(bench_dir: Optional[Path] = None) -> Iterator[Path]:
    """Hold the exclusive benchmark lock for the duration of the block.

    On POSIX the lock is an flock held for the process lifetime; the lock file
    records the owning PID and is unlinked on a clean exit, even when the block
    raises. Without fcntl the lock falls back to O_CREAT|O_EXCL. Raises
    ValueError if another run holds the lock.
    """
    if bench_dir is None:
        bench_dir = Path.home() / ".claude" / "bench"
    bench_dir.mkdir(parents=True, exist_ok=True)

    lock_path = bench_dir / "bench.lock"

    if fcntl is None:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise ValueError(f"Another bench run is in progress (lock held: {lock_path})")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(f"{os.getpid()}\n")
            yield lock_path
        finally:
            try:
                os.unlink(str(lock_path))
            except FileNotFoundError:
                pass
        return

    fd = _open_flocked(lock_path)
    try:
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        yield lock_path
    finally:
        # Unlink while still holding the lock, then release it.
        try:
            os.unlink(str(lock_path))
        except FileNotFoundError:
            pass
        os.close(fd)


def stage_names_from_proposals(proposals: Dict[str, Any]) -> List[str]:
    """Return the sorted real stage names targeted by non-already-done proposals.

    Metric names (see METRIC_NAMES) are excluded: they are not stages.
    """
    names: Set[str] = set()
    for proposal in proposals.get("proposals", []):
        if proposal.get("status") == "already-done":
            continue
        for name in proposal.get("stages", []):
            if name not in METRIC_NAMES:
                names.add(name)
    return sorted(names)


def default_telemetry_log() -> Path:
    """Return the default telemetry log path (the append-only events.jsonl)."""
    return Path.home() / ".claude" / "telemetry" / "events.jsonl"


def build_claude_command(plan_path: Path) -> List[str]:
    """Return the argument list that runs /implement-with-haiku on plan_path headlessly."""
    return ["claude", "-p", f"/implement-with-haiku {plan_path}"] + list(CLAUDE_FLAGS)


def telemetry_offset(log_path: Path) -> int:
    """Return the current byte size of the telemetry log, or 0 if it does not exist yet."""
    try:
        return log_path.stat().st_size
    except FileNotFoundError:
        return 0


def read_new_events(log_path: Path, offset: int) -> List[Dict[str, Any]]:
    """Return the JSON-object events appended to log_path after byte offset.

    If the log is now shorter than offset (it was rotated or truncated), the
    whole file is read. Lines that are not JSON objects are skipped.
    """
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            if f.tell() < offset:
                offset = 0
            f.seek(offset)
            data = f.read()
    except FileNotFoundError:
        return []
    events: List[Dict[str, Any]] = []
    for raw in data.splitlines():
        try:
            event = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _cwd_in(cwd: Any, worktree: Path) -> bool:
    """True if the event cwd is worktree or a directory inside it (symlinks resolved)."""
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        resolved = Path(cwd).resolve()
        root = worktree.resolve()
    except OSError:
        return False
    return resolved == root or root in resolved.parents


def summarize_run_telemetry(events: List[Dict[str, Any]], worktree: Path) -> Dict[str, Any]:
    """Reduce one run's newly appended telemetry events to stage timings.

    The run's command is the first command.begin for "implement-with-haiku"
    whose cwd is worktree (or inside it). Its stage.end events (matched by
    command_id) give stages[name] = sum of numeric elapsed_seconds. A stage.end
    with outcome.status "interrupted" or a truthy "swept" field makes the run
    invalid. Returns command_id, session_id, stages, command_status (the
    command.end outcome status, or None if there was no command.end) and
    invalid_reasons.
    """
    summary: Dict[str, Any] = {
        "command_id": None,
        "session_id": None,
        "stages": {},
        "command_status": None,
        "invalid_reasons": [],
    }
    begin = next(
        (
            e for e in events
            if e.get("event_type") == "command.begin"
            and e.get("command") == COMMAND_NAME
            and _cwd_in(e.get("cwd"), worktree)
        ),
        None,
    )
    if begin is None or not isinstance(begin.get("command_id"), str):
        summary["invalid_reasons"].append("no command.begin for implement-with-haiku in the run worktree")
        return summary

    command_id = begin["command_id"]
    summary["command_id"] = command_id
    summary["session_id"] = begin.get("session_id")
    stages: Dict[str, float] = {}
    swept = False
    for event in events:
        if event.get("command_id") != command_id:
            continue
        event_type = event.get("event_type")
        outcome = event.get("outcome")
        status = outcome.get("status") if isinstance(outcome, dict) else None
        if event_type == "command.end":
            summary["command_status"] = status
            continue
        if event_type != "stage.end":
            continue
        if status == "interrupted" or event.get("swept"):
            swept = True
        name = event.get("stage")
        elapsed = event.get("elapsed_seconds")
        if isinstance(name, str) and isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool):
            stages[name] = stages.get(name, 0.0) + float(elapsed)
    summary["stages"] = stages
    if swept:
        summary["invalid_reasons"].append(SWEPT_REASON)
    return summary


def parse_claude_output(stdout: str) -> Dict[str, Any]:
    """Best-effort parse of `claude -p --output-format json` stdout.

    Returns is_error (bool or None), result (str or None) and session_id
    (str or None); unparseable output yields all None.
    """
    info: Dict[str, Any] = {"is_error": None, "result": None, "session_id": None}
    try:
        data = json.loads(stdout)
    except (TypeError, ValueError):
        return info
    if not isinstance(data, dict):
        return info
    if isinstance(data.get("is_error"), bool):
        info["is_error"] = data["is_error"]
    if isinstance(data.get("result"), str):
        info["result"] = data["result"]
    if isinstance(data.get("session_id"), str):
        info["session_id"] = data["session_id"]
    return info


def units_from_commits(worktree: Path, base_sha: str) -> Optional[int]:
    """Count distinct `Unit-Id:` trailers on the worktree's commits since base_sha, or None.

    The command commits each round-1 unit with a `Unit-Id: <id>` trailer, so this
    count does not depend on how the model words its final summary. None when
    git fails or no commit carries the trailer.
    """
    proc = subprocess.run(
        ["git", "-C", str(worktree), "log", "--format=%(trailers:key=Unit-Id,valueonly)",
         f"{base_sha}..HEAD"],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        return None
    ids = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    return len(ids) or None


def units_from_result_line(text: Optional[str]) -> Optional[int]:
    """The last `UNITS: <n>` receipt line in the final message, or None."""
    matches = UNITS_LINE.findall(text or "")
    return int(matches[-1]) if matches else None


def units_from_result(text: Optional[str]) -> Optional[int]:
    """Return the unit count from the command's final message, or None.

    Prefers the last `UNITS: <n>` line (flow receipt shape). Outside a flow the
    final summary carries no receipt, so fall back to the TIMING block's
    `Round 1 (implement): <mm:ss>  [<n> units ...]` line, and then to the
    round-1 section's `Units: <n>` line (the model sometimes omits TIMING).
    """
    if not text:
        return None
    matches = UNITS_LINE.findall(text)
    if matches:
        return int(matches[-1])
    timing = ROUND1_UNITS_LINE.findall(text)
    if timing:
        return int(timing[-1])
    summary = SUMMARY_UNITS_LINE.findall(text)
    return int(summary[-1]) if summary else None


def determine_outcome(returncode: int, is_error: Optional[bool], command_status: Optional[str]) -> str:
    """Combine the claude exit code, its is_error flag and the command.end status into one outcome.

    "success" needs exit 0, is_error not true, and a command.end with status
    success; otherwise a short reason naming what failed.
    """
    if returncode != 0:
        return f"claude exit {returncode}"
    if is_error:
        return "claude reported is_error"
    if command_status is None:
        return "no command.end"
    if command_status != "success":
        return f"command.end {command_status}"
    return "success"


def build_run_record(
    *,
    batch: str,
    run_index: int,
    base_sha: str,
    fixture_version: int,
    expected_units: int,
    tooling_sha: str,
    started_at: str,
    ended_at: str,
    wall_seconds: float,
    outcome: str,
    units: Optional[int],
    stages: Dict[str, float],
    claude_command: List[str],
    claude_exit_code: int,
    telemetry_path: Path,
    command_id: Optional[str] = None,
    session_id: Optional[str] = None,
    telemetry_reasons: Optional[List[str]] = None,
    load: Optional[Dict[str, Optional[float]]] = None,
    required_stages: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Build a run record and set valid/invalid_reasons from validate_record.

    wall_seconds is the real elapsed time of the claude process (the total that
    select and report use); stages are per-stage sums from telemetry and may
    overlap. units is None when the run did not report a unit count, which
    validate_record flags. Metrics nothing measures yet (tool calls, ledger
    calls, the serial test loop, Opus judge count) are null, not zero.
    """
    record: Dict[str, Any] = {
        "batch": batch,
        "run_index": run_index,
        "tooling_sha": tooling_sha,
        "base_sha": base_sha,
        "fixture_version": fixture_version,
        "expected_units": expected_units,
        "started_at": started_at,
        "ended_at": ended_at,
        "wall_seconds": wall_seconds,
        "job_count": os.cpu_count() or 1,
        "load": load if load is not None else {},
        "machine": {"cpu_count": os.cpu_count(), "platform": sys.platform},
        "outcome": outcome,
        "units": units,
        "stages": dict(stages),
        "claude_command": list(claude_command),
        "claude_flags": list(CLAUDE_FLAGS),
        "claude_exit_code": claude_exit_code,
        "command_id": command_id,
        "session_id": session_id,
        "tool_calls": None,
        "ledger_calls": None,
        "serial_test_loop_seconds": None,
        "judge_opus_count": None,
        "telemetry_path": str(telemetry_path),
        "valid": True,
        "invalid_reasons": [],
    }
    _, reasons = validate_record(record, required_stages)
    reasons = list(telemetry_reasons or []) + reasons
    record["valid"] = not reasons
    record["invalid_reasons"] = reasons
    return record


def _git(repo: Path, args: List[str]) -> None:
    """Run a git command in repo with an argument list; raise ValueError on failure."""
    result = subprocess.run(
        ["git", "-C", str(repo)] + args,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args)} failed: {result.stderr.strip()}")


def _loadavg() -> Optional[float]:
    """Return the 1-minute load average, or None where it is unavailable."""
    try:
        return os.getloadavg()[0]
    except (AttributeError, OSError):
        return None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def _local_branches(repo: Path) -> Set[str]:
    """The names of the repo's local branches (refs/heads)."""
    out = subprocess.run(
        ["git", "-C", str(repo), "for-each-ref", "--format=%(refname:short)", "refs/heads"],
        capture_output=True, text=True, check=True,
    ).stdout
    return {line for line in out.splitlines() if line}


def run_once(
    *,
    repo: Path,
    fixture: Dict[str, Any],
    plan_text: str,
    batch: str,
    run_index: int,
    tooling_sha: str,
    telemetry_log: Path,
    runner: Runner = subprocess.run,
    required_stages: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Run /implement-with-haiku once in a fresh worktree at base_sha; return its record.

    The worktree is on its own throwaway branch (the command refuses a
    detached HEAD). The worktree and the copied plan live in a new temp
    directory that is removed afterwards, even on failure, and every local
    branch created during the run (the throwaway branch and any branch the
    command made) is deleted, so runs never see each other's branches. runner is called once, for claude,
    with an argument list, cwd=<worktree>, capture_output and text.
    """
    base_sha = fixture["base_sha"]
    target_config = fixture["target_config"]
    root = Path(tempfile.mkdtemp(prefix="bench-implement-")).resolve()
    worktree = root / "worktree"
    plan_path = root / "plan.md"
    run_branch = "bench-run-" + root.name[len("bench-implement-"):]
    branches_before = _local_branches(repo)
    added = False
    try:
        _git(repo, ["worktree", "add", "-b", run_branch, str(worktree), base_sha])
        added = True
        claude_dir = worktree / ".claude"
        claude_dir.mkdir(exist_ok=True)
        (claude_dir / "repo-cache.json").write_text(json.dumps(target_config["repo_cache"], indent=2) + "\n")
        (claude_dir / "project.yaml").write_text(target_config["project_yaml"])
        plan_path.write_text(plan_text)

        command = build_claude_command(plan_path)
        offset = telemetry_offset(telemetry_log)
        load_before = _loadavg()
        started_at = _utc_now()
        t0 = time.monotonic()
        result = runner(command, cwd=str(worktree), capture_output=True, text=True, check=False)
        wall_seconds = time.monotonic() - t0
        ended_at = _utc_now()
        load_after = _loadavg()

        summary = summarize_run_telemetry(read_new_events(telemetry_log, offset), worktree)
        claude_info = parse_claude_output(result.stdout)
        outcome = determine_outcome(result.returncode, claude_info["is_error"], summary["command_status"])
        units = units_from_result_line(claude_info["result"])
        if units is None:
            units = units_from_commits(worktree, base_sha)
        if units is None:
            units = units_from_result(claude_info["result"])
        return build_run_record(
            batch=batch,
            run_index=run_index,
            base_sha=base_sha,
            fixture_version=fixture["fixture_version"],
            expected_units=fixture["expected_units"],
            tooling_sha=tooling_sha,
            started_at=started_at,
            ended_at=ended_at,
            wall_seconds=wall_seconds,
            outcome=outcome,
            units=units,
            stages=summary["stages"],
            claude_command=command,
            claude_exit_code=result.returncode,
            telemetry_path=telemetry_log,
            command_id=summary["command_id"],
            session_id=claude_info["session_id"] or summary["session_id"],
            telemetry_reasons=summary["invalid_reasons"],
            load={"before": load_before, "after": load_after},
            required_stages=required_stages,
        )
    finally:
        if added:
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        shutil.rmtree(str(root), ignore_errors=True)
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "prune"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        for branch in sorted(_local_branches(repo) - branches_before):
            subprocess.run(
                ["git", "-C", str(repo), "branch", "-D", branch],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )


def run_batch(
    *,
    repo: Path,
    fixture_dir: Path,
    batch: str,
    runs: int,
    out_dir: Path,
    tooling_sha: str,
    telemetry_log: Path,
    runner: Runner = subprocess.run,
    bench_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Run the batch sequentially under the benchmark lock; write <out>/<batch>-<n>.json per run.

    Refuses to start if any output file already exists. Returns the records.
    """
    if runs < 1:
        raise ValueError(f"--runs must be at least 1, got {runs}")
    if not is_sha(tooling_sha):
        raise ValueError(f"--tooling-sha is not a 40-character SHA: {tooling_sha!r}")
    fixture = verify_fixture(fixture_dir, repo)
    plan_text = (fixture_dir / "plan.md").read_text()
    targets = [out_dir / f"{batch}-{n}.json" for n in range(1, runs + 1)]
    existing = [str(t) for t in targets if t.exists()]
    if existing:
        raise ValueError(f"refusing to overwrite existing run records: {', '.join(existing)}")

    records: List[Dict[str, Any]] = []
    with bench_lock(bench_dir):
        check_preconditions(fixture_dir, repo, batch, tooling_sha)
        required_stages = stage_names_from_proposals(load_proposals(fixture_dir / "proposals.json"))
        out_dir.mkdir(parents=True, exist_ok=True)
        for n, target in enumerate(targets, start=1):
            record = run_once(
                repo=repo,
                fixture=fixture,
                plan_text=plan_text,
                batch=batch,
                run_index=n,
                tooling_sha=tooling_sha,
                telemetry_log=telemetry_log,
                runner=runner,
                required_stages=required_stages,
            )
            target.write_text(json.dumps(record, indent=2) + "\n")
            records.append(record)
    return records


def validate_record(
    record: Dict[str, Any],
    required_stages: Optional[List[str]] = None,
) -> Tuple[bool, List[str]]:
    """Validate a run record for comparison use.

    A record is valid only if it has the required keys with the right types,
    a positive numeric wall_seconds, numeric stages including every stage in
    required_stages, units equal to expected_units, outcome "success", and,
    when it carries them, valid true and no invalid_reasons.

    required_stages defaults to the stage names targeted by the default
    proposals.json.

    Returns (is_valid, reasons) where reasons is a list of validation errors.
    """
    required_keys = {
        "tooling_sha": str,
        "base_sha": str,
        "fixture_version": int,
        "expected_units": int,
        "job_count": int,
        "outcome": str,
        "units": int,
        "stages": dict,
    }

    if required_stages is None:
        required_stages = stage_names_from_proposals(load_proposals(default_proposals_path()))

    reasons: List[str] = []

    for key, key_type in required_keys.items():
        if key not in record:
            reasons.append(f"missing key: {key}")
        elif key_type is int:
            if not is_int(record[key]):
                reasons.append(f"{key} has wrong type: {type(record[key]).__name__}, expected int")
        elif not isinstance(record[key], key_type):
            reasons.append(f"{key} has wrong type: {type(record[key]).__name__}, expected {key_type.__name__}")

    wall = record.get("wall_seconds")
    if "wall_seconds" not in record:
        reasons.append("missing key: wall_seconds")
    elif not (isinstance(wall, (int, float)) and not isinstance(wall, bool) and wall > 0):
        reasons.append(f"wall_seconds must be a positive number, got {wall!r}")

    stages = record.get("stages")
    if isinstance(stages, dict):
        if not stages:
            reasons.append("no stage telemetry recorded")
        for name, value in stages.items():
            if not _is_number(value):
                reasons.append(f"stage {name} is not a number: {value!r}")
        for stage_name in required_stages:
            if stage_name not in stages:
                reasons.append(f"missing stage: {stage_name}")

    units = record.get("units")
    expected = record.get("expected_units")
    if units is None:
        reasons.append("unit count unknown")
    elif units != expected:
        reasons.append(f"unit count: expected {expected}, got {units}")

    outcome = record.get("outcome")
    if isinstance(outcome, str) and outcome != "success":
        reasons.append(f"outcome: {outcome}")

    if "valid" in record and record["valid"] is not True:
        reasons.append("record marked invalid")
    prior = record.get("invalid_reasons")
    if prior:
        reasons.append(f"record has invalid_reasons: {prior}")

    return len(reasons) == 0, reasons


def load_proposals(proposals_path: Path) -> Dict[str, Any]:
    """Load proposals.json, raising ValueError on a missing file or bad content."""
    if not proposals_path.exists():
        raise ValueError(f"proposals.json not found at {proposals_path}")

    try:
        with open(proposals_path) as f:
            proposals = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"proposals.json is not valid JSON ({proposals_path}): {e}")

    if not isinstance(proposals, dict):
        raise ValueError(f"proposals.json must contain a JSON object: {proposals_path}")

    defaults = proposals.get("defaults", {})
    entries = proposals.get("proposals", [])
    if not isinstance(defaults, dict):
        raise ValueError(f"proposals.json 'defaults' must be an object: {proposals_path}")
    if not isinstance(entries, list) or not all(isinstance(p, dict) for p in entries):
        raise ValueError(f"proposals.json 'proposals' must be a list of objects: {proposals_path}")
    for p in entries:
        stages = p.get("stages", [])
        if not isinstance(stages, list) or not all(isinstance(s, str) for s in stages):
            raise ValueError(
                f"proposals.json proposal {p.get('id', '?')!r} has a 'stages' that is not a list of strings: {proposals_path}"
            )
        for key in ("min_share_pct", "min_seconds"):
            if key in p and not _is_number(p[key]):
                raise ValueError(
                    f"proposals.json proposal {p.get('id', '?')!r} has a non-numeric {key}: {proposals_path}"
                )
    return proposals


def _is_number(value: Any) -> bool:
    """Return True for ints and floats, rejecting bool."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load_run_files(run_dir: Path, pattern: str) -> List[Tuple[str, Optional[Dict[str, Any]]]]:
    """Read run records matching pattern in run_dir, sorted by file name.

    Returns (path, record) pairs. A file that is unreadable, malformed JSON, or
    not a JSON object yields (path, None) instead of raising.
    """
    entries: List[Tuple[str, Optional[Dict[str, Any]]]] = []
    if not run_dir.exists():
        return entries

    for file_path in sorted(run_dir.glob(pattern)):
        try:
            with open(file_path) as f:
                run = json.load(f)
        except (OSError, ValueError):
            entries.append((str(file_path), None))
            continue
        entries.append((str(file_path), run if isinstance(run, dict) else None))
    return entries


def partition_runs(
    run_dir: Path,
    pattern: str,
    required_stages: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Split the run records in run_dir into (valid records, invalid file paths).

    Every record is checked with validate_record; malformed files are invalid.
    """
    valid: List[Dict[str, Any]] = []
    invalid: List[str] = []
    for path, run in load_run_files(run_dir, pattern):
        if run is None or not validate_record(run, required_stages)[0]:
            invalid.append(path)
        else:
            valid.append(run)
    return valid, invalid


def mean_wall_seconds(runs: List[Dict[str, Any]]) -> float:
    """Mean of the runs' wall_seconds (the real total; stage sums overlap and are not a total)."""
    if not runs:
        return 0.0
    return sum(run["wall_seconds"] for run in runs) / len(runs)


def select(before_dir: Path, proposals_path: Path) -> Dict[str, Any]:
    """Qualify proposals against the valid before-runs.

    Reads proposals.json and the before-*.json run records in before_dir.
    Every record is checked with validate_record against the stages that
    proposals.json targets; invalid and malformed files are skipped and named.
    A targeted metric key missing from a run contributes 0 seconds to that
    run's recoverable time.

    Each proposal is qualified when its recoverable time (the sum of its
    targeted stages, averaged over the valid runs) is at least min_share_pct of
    the mean wall_seconds or at least min_seconds (either bar suffices; the
    effective threshold is the lower of the two). Already-done proposals
    never qualify.

    Writes nothing; the caller writes the returned selection. Raises ValueError
    if fewer than two valid before-runs exist, naming the invalid files.
    """
    proposals = load_proposals(proposals_path)

    before_runs, invalid_paths = partition_runs(
        before_dir, "before-*.json", stage_names_from_proposals(proposals)
    )

    if len(before_runs) < 2:
        raise ValueError(
            f"fewer than 2 valid before-runs (found {len(before_runs)} valid): "
            f"{', '.join(invalid_paths)}"
        )

    # Build selection based on proposals
    defaults = proposals.get("defaults", {"min_share_pct": 5, "min_seconds": 180})
    min_share = defaults.get("min_share_pct", 5)
    min_seconds = defaults.get("min_seconds", 180)

    mean_total = mean_wall_seconds(before_runs)

    selection: Dict[str, Any] = {
        "fixture_version": proposals.get("fixture_version", 1),
        "runs": {"valid": len(before_runs), "invalid": len(invalid_paths), "invalid_files": invalid_paths},
        "proposals": [],
    }

    for proposal in proposals.get("proposals", []):
        prop_id = proposal.get("id", "unknown")
        status = proposal.get("status", "candidate")

        if status == "already-done":
            selection["proposals"].append({
                "id": prop_id,
                "status": "does-not-qualify",
                "reason": "already-done entries never qualify",
            })
        else:
            # Compute recoverable time: sum of targeted stages, averaged over before-runs
            targeted_stages = proposal.get("stages", [])
            proposal_min_share_pct = proposal.get("min_share_pct", min_share)
            proposal_min_seconds = proposal.get("min_seconds", min_seconds)

            # For each before-run, sum the targeted stage times
            recoverable_times = []
            for run in before_runs:
                stages = run.get("stages", {})
                if isinstance(stages, dict):
                    recoverable_time = sum(stages.get(stage_name, 0) for stage_name in targeted_stages)
                    recoverable_times.append(recoverable_time)

            # Average recoverable time across before-runs
            mean_recoverable = sum(recoverable_times) / len(recoverable_times) if recoverable_times else 0

            # Compute thresholds. The win rule is OR: either bar suffices, so the
            # effective threshold is the lower of the share bar and the seconds bar.
            min_share_seconds = mean_total * (proposal_min_share_pct / 100)
            threshold = min(min_share_seconds, proposal_min_seconds)

            # Qualifies if mean_recoverable >= threshold (i.e. meets either bar)
            if mean_recoverable >= threshold:
                selection["proposals"].append({
                    "id": prop_id,
                    "status": "qualifies",
                    "numbers": {
                        "mean_total_wall": mean_total,
                        "mean_recoverable": mean_recoverable,
                        "threshold": threshold,
                        "min_share_pct": proposal_min_share_pct,
                        "min_seconds": proposal_min_seconds,
                    },
                })
            else:
                selection["proposals"].append({
                    "id": prop_id,
                    "status": "does-not-qualify",
                    "reason": f"recoverable {mean_recoverable:.1f}s < threshold {threshold:.1f}s",
                })

    return selection


def compare_values(before_values: List[float], after_values: List[float]) -> Dict[str, Any]:
    """Mean, range, delta and verdict for one measure across two non-empty batches.

    The verdict is "real" if |delta| exceeds the larger of the two ranges,
    else "within-noise".
    """
    before_mean = sum(before_values) / len(before_values)
    after_mean = sum(after_values) / len(after_values)
    before_range = max(before_values) - min(before_values)
    after_range = max(after_values) - min(after_values)
    delta = after_mean - before_mean
    verdict = "real" if abs(delta) > max(before_range, after_range) else "within-noise"
    return {
        "before_mean": before_mean,
        "before_range": before_range,
        "after_mean": after_mean,
        "after_range": after_range,
        "delta": delta,
        "verdict": verdict,
    }


def report(
    before_dir: Path,
    after_dir: Path,
    required_stages: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Compare valid before and after run records, compute deltas and verdicts.

    Every record is checked with validate_record (against the stages the
    default proposals.json targets); invalid and malformed files are skipped
    and counted. A stage missing from a run is absent for that run (it is not
    counted as 0 seconds). The total is the mean wall_seconds, not a sum of
    stages, which overlap.
    """
    before_runs, before_invalid = partition_runs(before_dir, "before-*.json", required_stages)
    after_runs, after_invalid = partition_runs(after_dir, "after-*.json", required_stages)

    report_data: Dict[str, Any] = {
        "runs": {
            "before": {"valid": len(before_runs), "invalid": len(before_invalid)},
            "after": {"valid": len(after_runs), "invalid": len(after_invalid)},
        },
        "total": None,
        "stages": {},
        "limitations": [
            "time-of-day/API speed drift between batches can affect results",
            "model-driven stages are noisy and show variance not covered by this analysis",
        ],
    }

    def stage_values(runs: List[Dict[str, Any]], name: str) -> List[float]:
        values = []
        for run in runs:
            stages = run.get("stages", {})
            if isinstance(stages, dict) and name in stages:
                values.append(stages[name])
        return values

    # Collect all stage names
    all_stages: Set[str] = set()
    for run in before_runs + after_runs:
        stages = run.get("stages", {})
        if isinstance(stages, dict):
            all_stages.update(stages.keys())

    for stage_name in sorted(all_stages):
        before_values = stage_values(before_runs, stage_name)
        after_values = stage_values(after_runs, stage_name)
        if before_values and after_values:
            report_data["stages"][stage_name] = compare_values(before_values, after_values)

    if before_runs and after_runs:
        report_data["total"] = compare_values(
            [run["wall_seconds"] for run in before_runs],
            [run["wall_seconds"] for run in after_runs],
        )

    return report_data


def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Unattended sequential benchmark runner for /implement-with-haiku"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # run command
    run_parser = subparsers.add_parser("run", help="Run the benchmark batch (calls the claude CLI)")
    run_parser.add_argument("--tooling-sha", required=True, help="Full 40-character git SHA of tooling to test")
    run_parser.add_argument("--batch", required=True, choices=["before", "after"], help="Batch type")
    run_parser.add_argument("--runs", type=int, default=2, help="Number of runs")
    run_parser.add_argument("--out", type=Path, required=True, help="Output directory")
    run_parser.add_argument(
        "--telemetry-log",
        type=Path,
        default=None,
        help="Telemetry event log to read stage timings from (default: ~/.claude/telemetry/events.jsonl)",
    )

    # select command
    select_parser = subparsers.add_parser("select", help="Select candidates from proposals")
    select_parser.add_argument("--before", type=Path, required=True, help="Before runs directory")
    select_parser.add_argument(
        "--proposals",
        type=Path,
        default=None,
        help="Path to proposals.json (default: benchmarks/implement-with-haiku/proposals.json in this checkout)",
    )

    # report command
    report_parser = subparsers.add_parser("report", help="Report on before/after results")
    report_parser.add_argument("--before", type=Path, required=True, help="Before runs directory")
    report_parser.add_argument("--after", type=Path, required=True, help="After runs directory")

    args = parser.parse_args()

    try:
        if args.command == "run":
            records = run_batch(
                repo=Path(__file__).resolve().parent.parent,
                fixture_dir=default_fixture_dir(),
                batch=args.batch,
                runs=args.runs,
                out_dir=args.out,
                tooling_sha=args.tooling_sha,
                telemetry_log=args.telemetry_log if args.telemetry_log is not None else default_telemetry_log(),
            )
            invalid = 0
            for record in records:
                name = f"{record['batch']}-{record['run_index']}.json"
                if record["valid"]:
                    print(f"{name}: valid, wall {record['wall_seconds']:.1f}s")
                else:
                    invalid += 1
                    print(f"{name}: INVALID ({'; '.join(record['invalid_reasons'])})")
            if invalid:
                print(f"Error: {invalid} of {len(records)} runs invalid", file=sys.stderr)
                return 1

        elif args.command == "select":
            proposals_path = args.proposals if args.proposals is not None else default_proposals_path()
            selection = select(args.before, proposals_path)

            selection_path = args.before / "selection.json"
            with open(selection_path, "w") as f:
                json.dump(selection, f, indent=2)

            print(f"Selection written to {selection_path}")

        elif args.command == "report":
            report_data = report(args.before, args.after)

            # Print report
            print("Benchmark Report")
            print("================")
            print("\nLimitations:")
            for limitation in report_data.get("limitations", []):
                print(f"  - {limitation}")

            runs = report_data["runs"]
            print(
                f"\nRuns: before {runs['before']['valid']} valid / {runs['before']['invalid']} invalid, "
                f"after {runs['after']['valid']} valid / {runs['after']['invalid']} invalid"
            )
            total = report_data.get("total")
            if total is not None:
                print("\nTotal (wall_seconds):")
                print(f"  Before: mean={total['before_mean']:.1f}s, range={total['before_range']:.1f}s")
                print(f"  After:  mean={total['after_mean']:.1f}s, range={total['after_range']:.1f}s")
                print(f"  Delta: {total['delta']:.1f}s, Verdict: {total['verdict']}")

            print("\nStage Results:")
            for stage_name, stats in report_data.get("stages", {}).items():
                print(f"\n{stage_name}:")
                print(f"  Before: mean={stats['before_mean']:.1f}s, range={stats['before_range']:.1f}s")
                print(f"  After:  mean={stats['after_mean']:.1f}s, range={stats['after_range']:.1f}s")
                print(f"  Delta: {stats['delta']:.1f}s, Verdict: {stats['verdict']}")

        return 0

    except (ValueError, OSError, subprocess.SubprocessError) as e:
        print(f"Error: {str(e)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
