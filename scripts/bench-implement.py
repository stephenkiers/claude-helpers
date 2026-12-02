#!/usr/bin/env python3
"""
Unattended sequential benchmark runner for /implement-with-haiku.

Records job count, load, machine spec, and per-stage/per-agent timing
from telemetry. Two runs per side (before/after) on fresh worktrees.

The "before" batch must run at a SHA that contains this PR's stage markers,
so "before" means "before the optimizations", not "before the PR".
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

try:
    import fcntl
except ImportError:  # non-POSIX: fall back to O_EXCL in bench_lock
    fcntl = None  # type: ignore[assignment]

SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")

# Metric keys named in proposals.json 'stages' that are not stage names.
METRIC_NAMES = frozenset({"ledger_calls_seconds", "serial_test_loop_seconds", "judge_opus_count"})


class RunNotBuiltError(Exception):
    """Raised when the `run` subcommand is invoked before it has been built."""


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

    if not proposals_path.exists():
        if batch == "before":
            raise ValueError("proposals.json not found for 'before' batch")
        raise ValueError("proposals.json not found")

    # Committed-ness is checked against the git repo that holds the fixture
    if not _git_ok(fixture_dir, ["ls-files", "--error-unmatch", "--", proposals_path.name]):
        if batch == "before":
            raise ValueError("proposals.json not committed for 'before' batch")
        raise ValueError("proposals.json must be committed")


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


def build_run_record(
    session_id: str,
    base_sha: str,
    fixture_version: int,
    expected_units: int,
    tooling_sha: str,
    started_at: str,
    ended_at: str,
    outcome: str,
    actual_units: int,
    telemetry_path: Path,
) -> Dict[str, Any]:
    """Build a run record from telemetry events and session data.

    Stage and agent timings are read from telemetry (stage.begin/stage.end and
    agent.begin/agent.end events). Telemetry parsing is not implemented yet, so
    stages stay empty and the record is marked invalid rather than reporting
    missing stages as zero seconds.
    """
    record: Dict[str, Any] = {
        "tooling_sha": tooling_sha,
        "base_sha": base_sha,
        "fixture_version": fixture_version,
        "expected_units": expected_units,
        "started_at": started_at,
        "ended_at": ended_at,
        "job_count": os.cpu_count() or 1,
        "outcome": outcome,
        "units": actual_units,
        "stages": {},
        "agents": {},
        "tool_calls": 0,
        "ledger_calls": {"count": 0, "seconds": 0},
        "serial_test_loop_seconds": 0,
        "judge_opus_count": 0,
        "telemetry_path": str(telemetry_path),
        "valid": actual_units == expected_units and outcome == "success",
        "invalid_reasons": [],
    }

    # Mark invalid if unit count doesn't match
    if actual_units != expected_units:
        record["valid"] = False
        record["invalid_reasons"].append(f"unit count: expected {expected_units}, got {actual_units}")

    if outcome != "success":
        record["valid"] = False
        record["invalid_reasons"].append(f"outcome: {outcome}")

    # No stage telemetry was parsed, so the record cannot support timing comparisons
    if not record["stages"]:
        record["valid"] = False
        record["invalid_reasons"].append("no stage telemetry recorded")

    return record


def validate_record(
    record: Dict[str, Any],
    required_stages: Optional[List[str]] = None,
) -> Tuple[bool, List[str]]:
    """Validate a run record for required keys and required proposal stages.

    required_stages defaults to the stage names targeted by the default
    proposals.json. A record missing any of them is invalid.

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
        "tool_calls": int,
        "ledger_calls": dict,
        "valid": bool,
    }

    if required_stages is None:
        required_stages = stage_names_from_proposals(load_proposals(default_proposals_path()))

    reasons = []

    for key, key_type in required_keys.items():
        if key not in record:
            reasons.append(f"missing key: {key}")
        elif key_type is int:
            if not is_int(record[key]):
                reasons.append(f"{key} has wrong type: {type(record[key]).__name__}, expected int")
        elif not isinstance(record[key], key_type):
            reasons.append(f"{key} has wrong type: {type(record[key]).__name__}, expected {key_type.__name__}")

    stages = record.get("stages")
    if isinstance(stages, dict):
        for stage_name in required_stages:
            if stage_name not in stages:
                reasons.append(f"missing stage: {stage_name}")

    # Check unit count validity
    if record.get("units") != record.get("expected_units"):
        if "unit count" not in str(record.get("invalid_reasons", [])):
            reasons.append("unit count mismatch")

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


def _check_run_shape(path: str, run: Dict[str, Any]) -> None:
    """Raise ValueError naming path if a run's stages are not an object of numbers."""
    stages = run.get("stages", {})
    if not isinstance(stages, dict) or not all(_is_number(v) for v in stages.values()):
        raise ValueError(f"run record has a 'stages' that is not an object of numbers: {path}")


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


def _valid_runs(run_dir: Path, pattern: str) -> List[Dict[str, Any]]:
    """Return the records in run_dir whose own 'valid' field is true.

    A record marked valid whose stages are malformed raises ValueError naming its file.
    """
    runs: List[Dict[str, Any]] = []
    for path, run in load_run_files(run_dir, pattern):
        if run is None or run.get("valid") is not True:
            continue
        _check_run_shape(path, run)
        runs.append(run)
    return runs


def select(before_dir: Path, proposals_path: Path) -> Dict[str, Any]:
    """Qualify proposals against the valid before-runs.

    Reads proposals.json and the before-*.json run records in before_dir.
    Only runs whose own "valid" field is true are used; this function does not
    re-validate records. Malformed run files count as invalid. Stage names in
    records are not required to match proposal names; a targeted stage missing
    from a run contributes 0 seconds to that run's recoverable time.

    Each proposal is qualified when its recoverable time (the sum of its
    targeted stages, averaged over the valid runs) is at least min_share_pct of
    the mean total wall time or at least min_seconds (either bar suffices; the
    effective threshold is the lower of the two). Already-done proposals
    never qualify.

    Writes nothing; the caller writes the returned selection. Raises ValueError
    if fewer than two valid before-runs exist, naming the invalid files.
    """
    proposals = load_proposals(proposals_path)

    entries = load_run_files(before_dir, "before-*.json")
    before_runs = _valid_runs(before_dir, "before-*.json")
    invalid_paths = [
        path for path, run in entries
        if run is None or run.get("valid") is not True
    ]

    if len(before_runs) < 2:
        raise ValueError(
            f"fewer than 2 valid before-runs (found {len(before_runs)} valid): "
            f"{', '.join(invalid_paths)}"
        )

    # Build selection based on proposals
    defaults = proposals.get("defaults", {"min_share_pct": 5, "min_seconds": 180})
    min_share = defaults.get("min_share_pct", 5)
    min_seconds = defaults.get("min_seconds", 180)

    # Compute mean total wall time from before runs
    total_times = []
    for run in before_runs:
        stages = run.get("stages", {})
        total_time = sum(stages.values()) if isinstance(stages, dict) else 0
        total_times.append(total_time)

    mean_total = sum(total_times) / len(total_times) if total_times else 0

    selection: Dict[str, Any] = {
        "fixture_version": proposals.get("fixture_version", 1),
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


def report(before_dir: Path, after_dir: Path) -> Dict[str, Any]:
    """Compare valid before and after run records, compute deltas and verdicts.

    Only runs whose "valid" field is true are included. A stage missing from a
    run is absent for that run (it is not counted as 0 seconds).
    """
    before_runs = _valid_runs(before_dir, "before-*.json")
    after_runs = _valid_runs(after_dir, "after-*.json")

    # Compute statistics per stage
    report_data: Dict[str, Any] = {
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

        if not before_values or not after_values:
            continue

        before_mean = sum(before_values) / len(before_values)
        after_mean = sum(after_values) / len(after_values)

        before_min = min(before_values)
        before_max = max(before_values)
        before_range = before_max - before_min

        after_min = min(after_values)
        after_max = max(after_values)
        after_range = after_max - after_min

        delta = after_mean - before_mean

        # Verdict: real if |delta| > max(before_range, after_range)
        max_range = max(before_range, after_range)
        verdict = "real" if abs(delta) > max_range else "within-noise"

        report_data["stages"][stage_name] = {
            "before_mean": before_mean,
            "before_range": before_range,
            "after_mean": after_mean,
            "after_range": after_range,
            "delta": delta,
            "verdict": verdict,
        }

    return report_data


def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Unattended sequential benchmark runner for /implement-with-haiku"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # run command
    run_parser = subparsers.add_parser("run", help="Run benchmark (not implemented yet; exits non-zero)")
    run_parser.add_argument("--tooling-sha", required=True, help="Full 40-character git SHA of tooling to test")
    run_parser.add_argument("--batch", required=True, choices=["before", "after"], help="Batch type")
    run_parser.add_argument("--runs", type=int, default=2, help="Number of runs")
    run_parser.add_argument("--out", type=Path, required=True, help="Output directory")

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
            repo_root = Path(__file__).resolve().parent.parent
            fixture_dir = default_fixture_dir()

            # Cheap checks first: fixture, tooling SHA, proposals.json
            verify_fixture(fixture_dir, repo_root)
            if not is_sha(args.tooling_sha):
                raise ValueError(f"--tooling-sha is not a 40-character SHA: {args.tooling_sha!r}")

            # Only now take the lock; it is released when the block exits
            with bench_lock():
                check_preconditions(fixture_dir, repo_root, args.batch, args.tooling_sha)

                # Not built yet. The planned steps are:
                # 1. Create fresh worktree at base_sha
                # 2. Run /implement-with-haiku with claude CLI
                # 3. Wait for process
                # 4. Read telemetry events
                # 5. Build and validate record
                # 6. Write to output file
                raise RunNotBuiltError(
                    "run is not implemented yet; no benchmark runs were executed"
                )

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

            print("\nStage Results:")
            for stage_name, stats in report_data.get("stages", {}).items():
                print(f"\n{stage_name}:")
                print(f"  Before: mean={stats['before_mean']:.1f}s, range={stats['before_range']:.1f}s")
                print(f"  After:  mean={stats['after_mean']:.1f}s, range={stats['after_range']:.1f}s")
                print(f"  Delta: {stats['delta']:.1f}s, Verdict: {stats['verdict']}")

        return 0

    except RunNotBuiltError as e:
        print(f"Error: {str(e)}", file=sys.stderr)
        return 2
    except (ValueError, OSError, subprocess.SubprocessError) as e:
        print(f"Error: {str(e)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
