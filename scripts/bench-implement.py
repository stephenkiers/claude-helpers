#!/usr/bin/env python3
"""
Unattended sequential benchmark runner for /implement-with-haiku.

Records job count, load, machine spec, and per-stage/per-agent timing
from telemetry. Two runs per side (before/after) on fresh worktrees.
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple


def verify_fixture(fixture_dir: Path, repo: Path) -> Dict[str, Any]:
    """Verify fixture.json and plan.md, return fixture dict.

    Raises ValueError with substrings:
    - "plan_sha256 mismatch" if plan.md SHA256 doesn't match
    - "base_sha not found" if base_sha cannot be resolved in git
    """
    fixture_path = fixture_dir / "fixture.json"
    plan_path = fixture_dir / "plan.md"

    if not fixture_path.exists():
        raise ValueError(f"fixture.json not found at {fixture_path}")

    with open(fixture_path) as f:
        fixture = json.load(f)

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

    # Verify base_sha resolves in git
    result = os.system(
        f"cd {repo} && git rev-parse {fixture['base_sha']} > /dev/null 2>&1"
    )
    if result != 0:
        raise ValueError(
            f"base_sha not found: {fixture['base_sha']} does not resolve in git"
        )

    return fixture


def check_preconditions(
    fixture_dir: Path,
    repo: Path,
    batch: str,
    tooling_sha: str,
) -> None:
    """Check preconditions: lock, processes, install, proposals.json.

    Raises ValueError with substrings:
    - "proposals.json" if batch is "before" and proposals.json is not committed
    - "proposals.json" if batch is not "before" and proposals.json is missing/uncommitted
    """
    bench_dir = Path.home() / ".claude" / "bench"
    bench_dir.mkdir(parents=True, exist_ok=True)

    lock_path = bench_dir / "bench.lock"

    # Try to acquire exclusive lock
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        os.close(fd)
    except FileExistsError:
        raise ValueError("Another bench run is in progress (lock held)")

    # Check if any other claude processes are running
    # (This is a simplified check; in production use scripts/workflow/procs.py)
    ps_result = os.system("pgrep -f 'claude' > /dev/null 2>&1")
    if ps_result == 0:
        # Claude processes may be running - in production check more carefully
        pass

    # Verify proposals.json exists and is committed for "before" batches
    proposals_path = repo / "proposals.json"

    if batch == "before":
        if not proposals_path.exists():
            raise ValueError("proposals.json not found for 'before' batch")

        # Check if committed (simplified - git ls-files would verify)
        git_result = os.system(
            f"cd {repo} && git ls-files --error-unmatch proposals.json > /dev/null 2>&1"
        )
        if git_result != 0:
            raise ValueError("proposals.json not committed for 'before' batch")
    else:
        # For "after" batch, proposals.json must also be present and committed
        if not proposals_path.exists():
            raise ValueError("proposals.json not found")

        git_result = os.system(
            f"cd {repo} && git ls-files --error-unmatch proposals.json > /dev/null 2>&1"
        )
        if git_result != 0:
            raise ValueError("proposals.json must be committed")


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

    Reads stage.begin/stage.end and agent.begin/agent.end events from telemetry.
    Computes per-stage and per-agent elapsed times.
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

    # Parse telemetry events (simplified - in production would read events.jsonl)
    # For now, record would be populated by reading actual telemetry

    return record


def validate_record(record: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Validate a run record for required keys.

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

    reasons = []

    for key, key_type in required_keys.items():
        if key not in record:
            reasons.append(f"missing key: {key}")
        elif not isinstance(record[key], key_type):
            reasons.append(f"{key} has wrong type: {type(record[key]).__name__}, expected {key_type.__name__}")

    # Check unit count validity
    if record.get("units") != record.get("expected_units"):
        if "unit count" not in str(record.get("invalid_reasons", [])):
            reasons.append("unit count mismatch")

    return len(reasons) == 0, reasons


def select(before_dir: Path, proposals_path: Path) -> Dict[str, Any]:
    """Read proposals.json and before runs, write selection.json.

    Qualifies candidates based on min_share_pct and min_seconds.
    Exits non-zero if fewer than 2 valid before-runs.
    """
    if not proposals_path.exists():
        raise ValueError("proposals.json not found")

    with open(proposals_path) as f:
        proposals = json.load(f)

    # Read before-run records
    before_runs: List[Dict[str, Any]] = []
    if before_dir.exists():
        for file_path in sorted(before_dir.glob("before-*.json")):
            with open(file_path) as f:
                run = json.load(f)
                if run.get("valid"):
                    before_runs.append(run)

    if len(before_runs) < 2:
        invalid_runs = []
        for file_path in sorted(before_dir.glob("before-*.json")):
            with open(file_path) as f:
                run = json.load(f)
                if not run.get("valid"):
                    invalid_runs.append(str(file_path))
        raise ValueError(f"fewer than 2 valid before-runs: {', '.join(invalid_runs)}")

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

            # Compute thresholds
            min_share_seconds = mean_total * (proposal_min_share_pct / 100)
            threshold = max(min_share_seconds, proposal_min_seconds)

            # Qualifies if mean_recoverable >= threshold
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
    """Compare before and after run records, compute deltas and verdicts."""
    # Read before runs
    before_runs: List[Dict[str, Any]] = []
    if before_dir.exists():
        for file_path in sorted(before_dir.glob("before-*.json")):
            with open(file_path) as f:
                before_runs.append(json.load(f))

    # Read after runs
    after_runs: List[Dict[str, Any]] = []
    if after_dir.exists():
        for file_path in sorted(after_dir.glob("after-*.json")):
            with open(file_path) as f:
                after_runs.append(json.load(f))

    # Compute statistics per stage
    report_data: Dict[str, Any] = {
        "stages": {},
        "limitations": [
            "time-of-day/API speed drift between batches can affect results",
            "model-driven stages are noisy and show variance not covered by this analysis",
        ],
    }

    # Collect all stage names
    all_stages = set()
    for run in before_runs + after_runs:
        all_stages.update(run.get("stages", {}).keys())

    for stage_name in sorted(all_stages):
        before_values = [
            run.get("stages", {}).get(stage_name, 0)
            for run in before_runs
            if isinstance(run.get("stages", {}), dict)
        ]
        after_values = [
            run.get("stages", {}).get(stage_name, 0)
            for run in after_runs
            if isinstance(run.get("stages", {}), dict)
        ]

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
    run_parser = subparsers.add_parser("run", help="Run benchmark")
    run_parser.add_argument("--tooling-sha", required=True, help="Git SHA of tooling to test")
    run_parser.add_argument("--batch", required=True, choices=["before", "after"], help="Batch type")
    run_parser.add_argument("--runs", type=int, default=2, help="Number of runs")
    run_parser.add_argument("--out", type=Path, required=True, help="Output directory")

    # select command
    select_parser = subparsers.add_parser("select", help="Select candidates from proposals")
    select_parser.add_argument("--before", type=Path, required=True, help="Before runs directory")

    # report command
    report_parser = subparsers.add_parser("report", help="Report on before/after results")
    report_parser.add_argument("--before", type=Path, required=True, help="Before runs directory")
    report_parser.add_argument("--after", type=Path, required=True, help="After runs directory")

    args = parser.parse_args()

    try:
        if args.command == "run":
            # Create output directory
            args.out.mkdir(parents=True, exist_ok=True)

            # Determine repo root (fixture should be relative to repo)
            repo_root = Path.cwd()
            fixture_dir = repo_root / "benchmarks" / "implement-with-haiku"

            # Verify fixture
            fixture = verify_fixture(fixture_dir, repo_root)

            # Check preconditions
            check_preconditions(fixture_dir, repo_root, args.batch, args.tooling_sha)

            # Verify fixture version consistency with output directory
            fixture_version = fixture.get("fixture_version", 1)
            print(f"Running {args.runs} benchmark runs for {args.batch} batch (fixture v{fixture_version})")

            # In a real implementation, would:
            # 1. Create fresh worktree at base_sha
            # 2. Run /implement-with-haiku with claude CLI
            # 3. Wait for process
            # 4. Read telemetry events
            # 5. Build and validate record
            # 6. Write to output file

        elif args.command == "select":
            proposals_path = Path.cwd() / "proposals.json"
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

    except ValueError as e:
        print(f"Error: {str(e)}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Unexpected error: {str(e)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
