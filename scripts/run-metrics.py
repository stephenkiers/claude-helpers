#!/usr/bin/env python3
"""
CLI for recording telemetry events to the local log.

Each subcommand reads hook payloads from stdin or environment, builds a telemetry event
via telemetry_schema, and appends it atomically to the log file. Designed to be called
from hook scripts and command docs.

Never writes prompts, code, diffs, or output content — only metadata. Explicitly discards
sensitive fields like last_assistant_message.
"""

import argparse
import json
import math
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, List, NamedTuple, Optional, TypeVar

# Add scripts/ to path so we can import telemetry_schema
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import telemetry_schema
import flow_agent_buckets

# Defense-in-depth constants
MAX_STDIN_BYTES = 1_048_576  # 1 MiB — hook payloads are small metadata blobs, never larger
MAX_FIELD_LEN = 4096  # defense-in-depth cap on any single pass-through metadata field

# diagnose: age past which an unmatched begin is reported as "stale" rather than "recent"
STALE_THRESHOLD_HOURS = 12


class StaleRecentSplit(NamedTuple):
    """Result of stale/recent split computation for unmatched begins."""
    stale_count: int
    recent_count: int
    unparseable_count: int


def _bounded(value, max_len=MAX_FIELD_LEN):
    """Truncate a string value to max_len chars; pass through non-strings unchanged."""
    if isinstance(value, str) and len(value) > max_len:
        return value[:max_len]
    return value


def _is_nonblank_str(value) -> bool:
    """True iff value is a str with non-whitespace content. The single definition of "blank"."""
    return isinstance(value, str) and value.strip() != ""


def _field(payload, key):
    """Normalize a field: return UNKNOWN unless value is a non-empty string after stripping.

    If value is a string with non-whitespace content, return _bounded(value) (the original
    unstripped value, bounded to MAX_FIELD_LEN). Otherwise return UNKNOWN.
    """
    value = payload.get(key)
    if _is_nonblank_str(value):
        return _bounded(value)
    return telemetry_schema.UNKNOWN


# Alias: this tool always compares against timezone-aware values, so a naive
# result can't be used safely — telemetry_schema._parse_iso_or_none already
# treats a naive parse the same as unparseable (returns None).
_parse_event_timestamp = telemetry_schema._parse_iso_or_none


# Agent data guard cutoff (ADR-0016 internal-stop amendment; #143, #267). Events before this
# instant predate the #267 hook fix, so the guard ignores them. The prose home of this value
# is docs/metrics.md, "Telemetry Health Check" — keep the two in sync.
AGENT_GUARD_CUTOFF = datetime(2026, 10, 13, 18, 58, 25, tzinfo=timezone.utc)

# session_ids of legacy test-fixture rows already sitting in the append-only log. They came from
# tests/test_usage_gate_cli_contract.py::run_agent_lifecycle (before #280 it wrote to the real log:
# floor-latch-sess, next-ask-sess, fresh-budget-sess) and from the smoketest* rows of a 2026-09-10
# manual smoke run that no file in the repo reproduces. `diagnose` drops exactly these ids.
# This list is CLOSED TO ADDITIONS: a new leak is fixed at source and caught by the temp-HOME guard
# in tests/run_all.py, never added here. See the #280 amendment in docs/adr/0016-usage-yield-telemetry.md.
# The default 30-day window still includes the 2026-10-13 leak rows until about 2026-11-12; after
# that the exclusion only matters for wider windows. Deletable with the pinned test once they age out.
KNOWN_FIXTURE_SESSION_IDS = frozenset({
    "floor-latch-sess", "next-ask-sess", "fresh-budget-sess",
    "smoketest1", "smoketest2", "smoketest3", "smoketest4", "smoketest5",
})
if AGENT_GUARD_CUTOFF.tzinfo is None:
    raise RuntimeError("AGENT_GUARD_CUTOFF must be timezone-aware")


def _aware_timestamp(value):
    """argparse type: an ISO-8601 timestamp that must be timezone-aware."""
    parsed = _parse_event_timestamp(value)
    if parsed is None:
        raise argparse.ArgumentTypeError(
            f"expected a timezone-aware ISO-8601 timestamp (e.g. 2026-10-13T18:58:25Z), got {value!r}"
        )
    return parsed


def _unit_fraction(value):
    """argparse type: a finite float with 0 <= x <= 1."""
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number in [0, 1], got {value!r}")
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise argparse.ArgumentTypeError(f"expected a finite number in [0, 1], got {value!r}")
    return number


def _positive_int(value):
    """argparse type: an integer >= 1."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected an integer >= 1, got {value!r}")
    if number < 1:
        raise argparse.ArgumentTypeError(f"expected an integer >= 1, got {value!r}")
    return number


_T = TypeVar("_T")


def _guarded_state_op(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> Optional[_T]:
    """Call a telemetry_schema state operation, swallowing OSError/PermissionError
    with a stderr warning instead of propagating (state I/O failures must never
    crash the CLI — the event still gets recorded, just without state-derived data).

    On best-effort failure (OSError or PermissionError), the stop falls back to agent.end
    rather than erroring. The caller should treat None return as a fallback condition.

    Returns fn's return value, or None if it raised OSError/PermissionError.
    """
    try:
        return fn(*args, **kwargs)
    except (OSError, PermissionError) as e:
        print(f"telemetry: state access failed: {e}", file=sys.stderr)
        return None


# Alias: identical logic to telemetry_schema._compute_elapsed_for_sweep (never a
# fabricated number on missing/unparseable timestamps or a negative delta — clock
# skew or corrupt state). Does not cap an unusually large forward delta from a
# mid-lifecycle clock jump (laptop sleep, NTP step) — such a delta is surfaced as
# a large-but-plausible elapsed_seconds rather than "unknown", since capping risks
# masking a genuinely long-running lifecycle.
_compute_elapsed = telemetry_schema._compute_elapsed_for_sweep


def read_stdin_json():
    """Read and parse JSON from stdin. Returns dict, or None on error (with message to stderr)."""
    try:
        raw = sys.stdin.buffer.read(MAX_STDIN_BYTES)
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError) as e:
        print(f"Error: could not parse JSON from stdin: {e}", file=sys.stderr)
        return None
    except EOFError:
        print("Error: expected JSON on stdin, got EOF", file=sys.stderr)
        return None


def cmd_session_begin(args):
    """Record a session.begin event from a SessionStart hook payload on stdin."""
    payload = read_stdin_json()
    if payload is None:
        sys.exit(1)

    session_id = _bounded(payload.get("session_id", telemetry_schema.UNKNOWN))
    cwd = _bounded(payload.get("cwd", telemetry_schema.UNKNOWN))
    repo = os.path.basename(cwd.rstrip("/")) if cwd != telemetry_schema.UNKNOWN else telemetry_schema.UNKNOWN
    timestamp = datetime.now(timezone.utc).isoformat()

    # Opportunistic cleanup of stale state files (24h cutoff)
    _guarded_state_op(telemetry_schema.prune_stale_state, args.state_dir, session_id)

    if session_id != telemetry_schema.UNKNOWN:
        _guarded_state_op(
            telemetry_schema.init_session_state,
            telemetry_schema.session_meta_path(session_id, args.state_dir),
            session_id,
            timestamp,
        )

    event = telemetry_schema.build_event(
        "session.begin",
        session_id=session_id,
        timestamp=timestamp,
        cwd=cwd,
        repo=repo,
    )
    telemetry_schema.append_event(args.log, event)
    print("session.begin recorded", file=sys.stderr)


def cmd_session_end(args):
    """Record a session.end event from a SessionEnd hook payload on stdin.

    Before emitting session.end, sweeps any open command/stage entries and emits
    interrupted end events for them.
    """
    payload = read_stdin_json()
    if payload is None:
        sys.exit(1)

    session_id = _bounded(payload.get("session_id", telemetry_schema.UNKNOWN))
    cwd = _bounded(payload.get("cwd", telemetry_schema.UNKNOWN))
    repo = os.path.basename(cwd.rstrip("/")) if cwd != telemetry_schema.UNKNOWN else telemetry_schema.UNKNOWN
    timestamp = datetime.now(timezone.utc).isoformat()

    elapsed_seconds = telemetry_schema.UNKNOWN
    if session_id != telemetry_schema.UNKNOWN:
        # Sweep open command/stage state (which also clears session_began_at atomically)
        # and emit interrupted end events only if the sweep actually succeeded
        result = _guarded_state_op(
            telemetry_schema.sweep_open_command_state,
            telemetry_schema.state_path(session_id, args.state_dir),
            telemetry_schema.session_meta_path(session_id, args.state_dir),
            session_id,
        )
        if result is not None:
            sweep_events, session_began_at = result
            # Only emit interrupted events if the sweep actually succeeded (persisted to state)
            if sweep_events:
                for event_info in sweep_events:
                    if event_info["event_type"] == "stage.end":
                        event = telemetry_schema.build_event(
                            "stage.end",
                            session_id=session_id,
                            timestamp=timestamp,
                            command_id=event_info["command_id"],
                            stage_id=event_info["stage_id"],
                            stage=event_info["stage"],
                            outcome=telemetry_schema.outcome_interrupted(),
                            elapsed_seconds=event_info["elapsed_seconds"],
                            swept=True,
                        )
                        telemetry_schema.append_event(args.log, event)
                    elif event_info["event_type"] == "command.end":
                        event = telemetry_schema.build_event(
                            "command.end",
                            session_id=session_id,
                            timestamp=timestamp,
                            command_id=event_info["command_id"],
                            command=event_info["command"],
                            outcome=telemetry_schema.outcome_interrupted(),
                            elapsed_seconds=event_info["elapsed_seconds"],
                            swept=True,
                        )
                        telemetry_schema.append_event(args.log, event)
            # Compute elapsed_seconds only if session_began_at was successfully cleared
            if session_began_at is not None:
                elapsed_seconds = _compute_elapsed(session_began_at, timestamp)

    event = telemetry_schema.build_event(
        "session.end",
        session_id=session_id,
        timestamp=timestamp,
        cwd=cwd,
        repo=repo,
        outcome=telemetry_schema.outcome_success(),
        elapsed_seconds=elapsed_seconds,
    )
    telemetry_schema.append_event(args.log, event)
    print("session.end recorded", file=sys.stderr)


def cmd_agent_begin(args):
    """Record an agent.begin event from a SubagentStart hook payload on stdin."""
    payload = read_stdin_json()
    if payload is None:
        sys.exit(1)

    session_id = _field(payload, "session_id")
    agent_id = _field(payload, "agent_id")
    agent_type = _field(payload, "agent_type")
    cwd = _field(payload, "cwd")
    repo = os.path.basename(cwd.rstrip("/")) if cwd != telemetry_schema.UNKNOWN else telemetry_schema.UNKNOWN
    # Map empty repo basename to UNKNOWN (os.path.basename("/") returns "")
    if repo == "":
        repo = telemetry_schema.UNKNOWN
    timestamp = datetime.now(timezone.utc).isoformat()

    if session_id != telemetry_schema.UNKNOWN and agent_id != telemetry_schema.UNKNOWN:
        _guarded_state_op(
            telemetry_schema.record_agent_began_at,
            telemetry_schema.session_meta_path(session_id, args.state_dir),
            session_id,
            agent_id,
            timestamp,
        )

    event = telemetry_schema.build_event(
        "agent.begin",
        session_id=session_id,
        timestamp=timestamp,
        agent_id=agent_id,
        agent_type=agent_type,
        cwd=cwd,
        repo=repo,
    )
    telemetry_schema.append_event(args.log, event)
    print("agent.begin recorded", file=sys.stderr)


def cmd_agent_end(args):
    """Record an agent.end or agent.internal_stop event from a SubagentStop hook payload on stdin.

    Explicitly discards last_assistant_message, background_tasks, and session_crons
    (never written to telemetry). SubagentStop hook carries no failure signal, so we
    record success as the default outcome.

    Parses agent_transcript_path if present, extracts token usage, and records it
    in the usage state. Internal-stop classification: if status is "path_not_a_file"
    (transcript doesn't exist) AND there is no matching begin event for this agent_id,
    the agent-end is classified as "internal" and emitted as agent.internal_stop instead
    of agent.end. Internal stops do not contribute to usage accounting or the usage gate
    floor_count.

    Identity-less stops (blank/missing session_id or agent_id) bypass classification and
    always emit as plain agent.end (never agent.internal_stop).

    State-op failure (OSError/PermissionError): if classification fails due to state file
    access issues, the stop falls back to agent.end rather than erroring (best-effort contract).

    Parse failures are logged to stderr with the exception class and message, but
    never written to events.jsonl. Status values distinguish: no_transcript_path
    (not provided), path_not_a_file (path doesn't exist), parse_raised (exception),
    parsed_empty (well-formed but zero tokens), counted (success).
    """
    payload = read_stdin_json()
    if payload is None:
        sys.exit(1)

    # Explicitly ignore sensitive fields
    _ = payload.get("last_assistant_message")  # never used
    _ = payload.get("background_tasks")        # never used
    _ = payload.get("session_crons")           # never used

    session_id = _field(payload, "session_id")
    agent_id = _field(payload, "agent_id")
    agent_type = _field(payload, "agent_type")
    timestamp = datetime.now(timezone.utc).isoformat()
    recorded_at = timestamp

    elapsed_seconds = telemetry_schema.UNKNOWN
    tokens_dict = {"input": telemetry_schema.UNKNOWN, "output": telemetry_schema.UNKNOWN,
                   "cache_read": telemetry_schema.UNKNOWN, "cache_creation": telemetry_schema.UNKNOWN}
    token_confidence = None
    # Defensive default; always overwritten in the if/else chain below
    usage_status = "unparseable"

    agent_transcript_path = payload.get("agent_transcript_path")
    if not agent_transcript_path:
        usage_status = "no_transcript_path"
    else:
        transcript_path = Path(agent_transcript_path)
        if not transcript_path.is_file():
            usage_status = "path_not_a_file"
        else:
            try:
                parse_result = telemetry_schema.parse_transcript_tokens(transcript_path)
                tokens_dict = parse_result.get("tokens", tokens_dict)
                token_confidence = "low"
                if telemetry_schema.counted_tokens(tokens_dict) is not None:
                    usage_status = "counted"
                else:
                    usage_status = "parsed_empty"
            except Exception as e:
                usage_status = "parse_raised"
                print(f"telemetry: agent.end transcript parse failed for agent_id={agent_id}: {type(e).__name__}: {e}", file=sys.stderr)

    is_internal = False
    if session_id != telemetry_schema.UNKNOWN and agent_id != telemetry_schema.UNKNOWN:
        result = _guarded_state_op(
            telemetry_schema.record_agent_end_classified,
            telemetry_schema.session_meta_path(session_id, args.state_dir),
            session_id,
            agent_id,
            tokens=tokens_dict,
            token_confidence=token_confidence,
            status=usage_status,
            recorded_at=recorded_at,
        )
        if result is not None:
            is_internal = result.internal
            elapsed_seconds = _compute_elapsed(result.began_at, timestamp)

    if is_internal:
        # Emit agent.internal_stop with no tokens/token_confidence/outcome
        event = telemetry_schema.build_event(
            "agent.internal_stop",
            session_id=session_id,
            timestamp=timestamp,
            agent_id=agent_id,
            agent_type=agent_type,
        )
        telemetry_schema.append_event(args.log, event)
        print("agent.internal_stop recorded", file=sys.stderr)
    else:
        # Emit agent.end as usual
        event = telemetry_schema.build_event(
            "agent.end",
            session_id=session_id,
            timestamp=timestamp,
            agent_id=agent_id,
            agent_type=agent_type,
            outcome=telemetry_schema.outcome_success(),
            elapsed_seconds=elapsed_seconds,
            tokens=tokens_dict,
            token_confidence=token_confidence,
        )
        telemetry_schema.append_event(args.log, event)
        print("agent.end recorded", file=sys.stderr)


def cmd_command_begin(args):
    """Record a command.begin event. Prints the command_id to stdout for callers to capture.

    Also opportunistically prunes stale state files (older than 24h) as a side effect.
    """
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", telemetry_schema.UNKNOWN)
    command_id = uuid.uuid4().hex
    cwd = os.getcwd()
    repo = os.path.basename(cwd.rstrip("/"))
    timestamp = datetime.now(timezone.utc).isoformat()

    # Validate resumed_from before any state-writing operations
    if args.resumed_from == "":
        print("Error: resumed_from must not be an empty string", file=sys.stderr)
        sys.exit(1)

    # Opportunistic cleanup of stale state files (24h cutoff)
    _guarded_state_op(telemetry_schema.prune_stale_state, args.state_dir, session_id)

    # Write state file if session_id is known
    if session_id != telemetry_schema.UNKNOWN:
        _guarded_state_op(
            telemetry_schema.init_command_state,
            telemetry_schema.state_path(session_id, args.state_dir),
            command_id,
            args.command,
            timestamp,
            session_id,
        )

    event = telemetry_schema.build_event(
        "command.begin",
        session_id=session_id,
        timestamp=timestamp,
        command_id=command_id,
        resumed_from=args.resumed_from,
        command=args.command,
        cwd=cwd,
        repo=repo,
        effort=args.effort,
        model=args.model,
        mode=args.mode,
        reviewer_count=args.reviewer_count,
    )
    try:
        telemetry_schema.append_event(args.log, event)
    except ValueError as e:
        print(f"Error: invalid telemetry event: {e}", file=sys.stderr)
        sys.exit(1)
    # Print bare command_id to stdout so callers can capture it
    print(command_id)


def _compute_stale_recent_split(all_begin_pairs, now, stale_threshold_hours):
    """Compute stale/recent split for unmatched begins, and count unparseable timestamps.

    Returns a StaleRecentSplit with fields stale_count, recent_count, unparseable_count.

    Unmatched begins are categorized by age: stale (>= stale_threshold_hours old) are
    likely abandoned/dropped; recent (< stale_threshold_hours old) may still be in progress.
    Begins with unparseable timestamps are tracked separately and excluded from both counts.

    Precondition: `now` must be timezone-aware (e.g., datetime.now(timezone.utc)).
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware (e.g., datetime.now(timezone.utc))")

    stale_count = 0
    recent_count = 0
    unparseable_count = 0

    for mapping, _ in all_begin_pairs:
        for begin, end in mapping.values():
            if not begin or end:
                continue
            ts_str = begin.get("timestamp", "")
            begin_ts = _parse_event_timestamp(ts_str)
            # Defense-in-depth: upstream filtering (validate_event in append_event) should
            # guarantee all logged events have parseable timestamps, but we track unparseable
            # ones here anyway to catch any regressions or edge cases that slip through.
            if begin_ts is None:
                unparseable_count += 1
                continue
            # begin_ts is guaranteed timezone-aware by _parse_event_timestamp, and now is
            # always timezone-aware (datetime.now(timezone.utc)), so this comparison is safe.
            age_hours = (now - begin_ts).total_seconds() / 3600
            if age_hours >= stale_threshold_hours:
                stale_count += 1
            else:
                recent_count += 1

    return StaleRecentSplit(stale_count, recent_count, unparseable_count)


def _build_optional_dict(pairs):
    """Build a dict from key/value pairs, returning None if the dict would be empty.

    Used by _build_findings_dict and _build_checks_dict to avoid duplication.
    Only includes pairs where value is not None.
    """
    result = {}
    for key, value in pairs:
        if value is not None:
            result[key] = value
    return result or None


def _build_findings_dict(args):
    """Build a findings dict from --findings-* CLI args, or None if none were passed.

    Only keys the caller actually supplied are included — findings tracking is
    "where applicable" per the event model, not every stage produces findings.
    """
    return _build_optional_dict((
        ("produced", args.findings_produced),
        ("accepted", args.findings_accepted),
        ("unique", args.findings_unique),
        ("rejected", args.findings_rejected),
        ("acted_upon", args.findings_acted_upon),
    ))


def _build_checks_dict(args):
    """Build a checks dict from --checks-* CLI args, or None if none were passed.

    Only keys the caller actually supplied are included — checks tracking is
    "where applicable" per the event model, not every stage produces checks.
    """
    return _build_optional_dict((
        ("executed", args.checks_executed),
        ("passed", args.checks_passed),
    ))


def _build_metric_kwargs(args):
    """Build kwargs for turns, retries, output_artifact_size from CLI args.

    Always populates all three keys (turns, retries, output_artifact_size) in the returned dict,
    using telemetry_schema.UNKNOWN as the sentinel for unset optional int values
    (matching the schema's "never a fabricated 0" rule). This ensures consistent dict shape
    regardless of which CLI flags were supplied by the caller.
    """
    return {
        "turns": args.turns if args.turns is not None else telemetry_schema.UNKNOWN,
        "retries": args.retries if args.retries is not None else telemetry_schema.UNKNOWN,
        "output_artifact_size": args.output_artifact_size if args.output_artifact_size is not None else telemetry_schema.UNKNOWN,
    }


def cmd_command_end(args):
    """Record a command.end event. Outcome is required; --command-id is optional (resolved from state).

    Falls back to `telemetry_schema.UNKNOWN` if state is also unavailable.
    """
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", telemetry_schema.UNKNOWN)
    timestamp = datetime.now(timezone.utc).isoformat()

    if args.outcome == "success":
        outcome = telemetry_schema.outcome_success()
    elif args.outcome == "failure":
        if not args.failure_class:
            print("Error: --failure-class is required when --outcome is failure", file=sys.stderr)
            sys.exit(1)
        outcome = telemetry_schema.outcome_failure(args.failure_class)
    elif args.outcome == "interrupted":
        outcome = telemetry_schema.outcome_interrupted()
    else:
        print(f"Error: invalid --outcome {args.outcome}", file=sys.stderr)
        sys.exit(1)

    command_id = telemetry_schema.UNKNOWN
    state_mismatch = None
    elapsed_seconds = telemetry_schema.UNKNOWN
    # Was our own resolution the one that actually cleared the entry? Used only to
    # skip a redundant re-clear log line, never to gate emission — a command-end
    # with no matching entry (never begun, wrong id, or already swept) still emits
    # its outcome; state resolution enriches the event, it never gates whether the
    # event happens (see _guarded_state_op's docstring).
    cleared = False
    if session_id != telemetry_schema.UNKNOWN:
        resolution = _guarded_state_op(
            telemetry_schema.resolve_and_clear_command_state,
            telemetry_schema.state_path(session_id, args.state_dir),
            session_id,
            args.command_id,
            args.command,
        )
        if resolution is not None:
            command_id, state_mismatch, cleared, began_at = resolution
            # Only compute elapsed_seconds if there's no state mismatch
            if state_mismatch is None:
                elapsed_seconds = _compute_elapsed(began_at, timestamp)
    if args.command_id:
        command_id = args.command_id
    if not command_id:
        command_id = telemetry_schema.UNKNOWN

    metric_kwargs = _build_metric_kwargs(args)
    event = telemetry_schema.build_event(
        "command.end",
        session_id=session_id,
        timestamp=timestamp,
        command_id=command_id,
        command=args.command,
        outcome=outcome,
        state_mismatch=state_mismatch,
        elapsed_seconds=elapsed_seconds,
        findings=_build_findings_dict(args),
        checks=_build_checks_dict(args),
        turns=metric_kwargs["turns"],
        retries=metric_kwargs["retries"],
        output_artifact_size=metric_kwargs["output_artifact_size"],
    )
    try:
        telemetry_schema.append_event(args.log, event)
    except ValueError as e:
        print(f"Error: invalid telemetry event: {e}", file=sys.stderr)
        sys.exit(1)

    print("command.end recorded", file=sys.stderr)


def cmd_stage_begin(args):
    """Record a stage.begin event. Prints the stage_id to stdout for callers to capture.

    --command-id is optional; resolved from state file if not explicitly provided.
    """
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", telemetry_schema.UNKNOWN)
    stage_id = uuid.uuid4().hex
    timestamp = datetime.now(timezone.utc).isoformat()

    command_id = telemetry_schema.UNKNOWN
    if session_id != telemetry_schema.UNKNOWN:
        resolved_cmd_id = _guarded_state_op(
            telemetry_schema.resolve_and_set_stage_state,
            telemetry_schema.state_path(session_id, args.state_dir),
            session_id,
            args.command_id,
            stage_id,
            args.stage,
            timestamp,
        )
        if resolved_cmd_id is not None:
            command_id = resolved_cmd_id
    if not command_id:
        command_id = telemetry_schema.UNKNOWN

    event = telemetry_schema.build_event(
        "stage.begin",
        session_id=session_id,
        timestamp=timestamp,
        stage_id=stage_id,
        stage=args.stage,
        command_id=command_id,
    )
    telemetry_schema.append_event(args.log, event)

    # Print bare stage_id to stdout so callers can capture it
    print(stage_id)


def cmd_stage_end(args):
    """Record a stage.end event. Outcome and stage are required; IDs are optional (resolved from state).

    Falls back to `telemetry_schema.UNKNOWN` if state is also unavailable.
    """
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", telemetry_schema.UNKNOWN)
    timestamp = datetime.now(timezone.utc).isoformat()

    if args.outcome == "success":
        outcome = telemetry_schema.outcome_success()
    elif args.outcome == "failure":
        if not args.failure_class:
            print("Error: --failure-class is required when --outcome is failure", file=sys.stderr)
            sys.exit(1)
        outcome = telemetry_schema.outcome_failure(args.failure_class)
    elif args.outcome == "interrupted":
        outcome = telemetry_schema.outcome_interrupted()
    else:
        print(f"Error: invalid --outcome {args.outcome}", file=sys.stderr)
        sys.exit(1)

    command_id = telemetry_schema.UNKNOWN
    stage_id = telemetry_schema.UNKNOWN
    state_mismatch = None
    elapsed_seconds = telemetry_schema.UNKNOWN
    # Was our own resolution the one that actually cleared the stage? Used only for
    # accuracy of state_mismatch/elapsed_seconds above, never to gate emission — a
    # stage-end with no matching open stage still emits its outcome; state
    # resolution enriches the event, it never gates whether the event happens (see
    # _guarded_state_op's docstring).
    cleared = False
    if session_id != telemetry_schema.UNKNOWN:
        resolution = _guarded_state_op(
            telemetry_schema.resolve_and_clear_stage_state,
            telemetry_schema.state_path(session_id, args.state_dir),
            session_id,
            args.command_id,
            args.stage_id,
            args.stage,
        )
        if resolution is not None:
            command_id, stage_id, state_mismatch, cleared, began_at = resolution
            # Only compute elapsed_seconds if there's no state mismatch
            if state_mismatch is None:
                elapsed_seconds = _compute_elapsed(began_at, timestamp)
    if not command_id:
        command_id = telemetry_schema.UNKNOWN
    if not stage_id:
        stage_id = telemetry_schema.UNKNOWN

    metric_kwargs = _build_metric_kwargs(args)
    event = telemetry_schema.build_event(
        "stage.end",
        session_id=session_id,
        timestamp=timestamp,
        stage_id=stage_id,
        stage=args.stage,
        command_id=command_id,
        outcome=outcome,
        state_mismatch=state_mismatch,
        elapsed_seconds=elapsed_seconds,
        findings=_build_findings_dict(args),
        checks=_build_checks_dict(args),
        turns=metric_kwargs["turns"],
        retries=metric_kwargs["retries"],
        output_artifact_size=metric_kwargs["output_artifact_size"],
        effort=args.effort,
        model=args.model,
        mode=args.mode,
        reviewer_count=args.reviewer_count,
    )
    try:
        telemetry_schema.append_event(args.log, event)
    except ValueError as e:
        print(f"Error: invalid telemetry event: {e}", file=sys.stderr)
        sys.exit(1)

    print("stage.end recorded", file=sys.stderr)


AGENT_GUARD_EVENT_TYPES = frozenset({"agent.begin", "agent.end", "agent.internal_stop"})
AGENT_GUARD_IDENTITY_FIELDS = ("agent_type", "agent_id", "session_id")
AGENT_GUARD_REPR_LIMIT = 80


class AgentGuardReport(NamedTuple):
    """Report-only counters from the agent data guard, never causing failures."""
    begins: int
    ends: int
    internal_stops: int
    unknown_agent_type: int
    unknown_ids: int
    attributable_internal_stops: int
    straddler_ends: int


class AgentGuardResult(NamedTuple):
    """Result of the agent data guard: violations fail diagnose, skipped/report never do."""
    violations: List[str]
    skipped: List[str]
    report: AgentGuardReport


def _short_repr(value) -> str:
    """repr(value), truncated to AGENT_GUARD_REPR_LIMIT characters plus an ellipsis for report lines."""
    try:
        text = repr(value)
    except (RecursionError, ValueError):
        return "<unrepresentable>"
    if len(text) > AGENT_GUARD_REPR_LIMIT:
        text = text[:AGENT_GUARD_REPR_LIMIT] + "..."
    return text


def _exceeds_allowed(ends: int, begins: int, tolerance: float) -> bool:
    """True iff ends > begins * (1 + tolerance), decided in exact integer arithmetic.

    The tolerance is taken from its decimal string (e.g. 0.15 -> 3/20), so boundary cases such
    as 100 begins / 115 ends at 0.15 are not misjudged by binary floating-point rounding.
    """
    allowed = Fraction(str(tolerance)) + 1
    return ends * allowed.denominator > begins * allowed.numerator


def check_agent_events(events: List[Any], since: datetime, tolerance: float, min_begins: int) -> AgentGuardResult:
    """Check agent events for blank identity fields and an agent.end count that outruns agent.begin.

    Preconditions:
    - `since` must be a tz-aware datetime (the CLI enforces this via argparse; direct callers must pass tz-aware values).
    - `tolerance` must be a float in [0, 1] (the CLI enforces this; direct callers must validate).
    - `min_begins` must be an int >= 1 (the CLI enforces this; direct callers must validate).

    Pure: no I/O, and it never raises on untyped JSON values (non-dict rows, non-str fields
    and timestamps are handled as data, not as errors). Note: the CLI path pre-filters events to
    dicts only before calling this function, so non-dict rows are unreachable in normal operation.

    Scope: agent.begin / agent.end / agent.internal_stop events whose timestamp parses and is
    >= since (inclusive). The guard counts raw events and does not use the id-keyed `agents`
    dict that the match rate uses; duplicate ids can therefore make the two numbers differ.
    That is intended.

    Check (a): agent_type, agent_id and session_id must each be a non-blank string. A missing
    key or a blank/non-str value is one violation per failing field. The "unknown" sentinel is
    NOT a violation; it is only reported. Saturation of agent_type/ids with "unknown" is NOT
    guarded; only the blank/missing/non-str condition fails.

    Check (b): begins = agent.begin count, ends = agent.end count (agent.internal_stop is
    excluded). If begins < min_begins the ratio check is skipped and the skip is recorded.
    Otherwise ends > begins * (1 + tolerance) is a violation. Fewer ends than begins never fails.

    `report` is always populated and never fails the guard. An agent.internal_stop whose
    agent_type is blank or non-str is not counted as typed (it is a check (a) violation).

    Straddlers are post-since agent.end events whose corresponding agent.begin was pre-since,
    counted as a report-only metric.
    """
    violations: List[str] = []
    skipped: List[str] = []
    begins_count = 0
    ends_count = 0
    internal_stops_count = 0
    unknown_agent_type_count = 0
    unknown_ids_count = 0
    attributable_internal_stops_count = 0
    straddler_ends_count = 0

    # Track pre-since begin IDs to detect straddlers later
    presince_begin_ids = set()
    scoped = []
    for event in events:
        if not isinstance(event, dict):
            continue
        event_type = event.get("event_type")
        if not isinstance(event_type, str) or event_type not in AGENT_GUARD_EVENT_TYPES:
            continue
        raw_ts = event.get("timestamp")
        ts = _parse_event_timestamp(raw_ts) if isinstance(raw_ts, str) else None
        if ts is None:
            continue
        # Track pre-since begins for straddler detection
        if ts < since and event_type == "agent.begin" and _is_nonblank_str(event.get("agent_id")):
            presince_begin_ids.add(event.get("agent_id"))
        # Only process post-since events for the guard check
        if ts >= since:
            scoped.append((event, event_type, raw_ts))

    begin_ids = set()
    for event, event_type, _ in scoped:
        if event_type == "agent.begin" and _is_nonblank_str(event.get("agent_id")):
            begin_ids.add(event.get("agent_id"))

    for event, event_type, raw_ts in scoped:
        # All scoped events have a parseable string timestamp (checked during scoping).
        ts_label = raw_ts

        # Check (a): identity fields
        for field in AGENT_GUARD_IDENTITY_FIELDS:
            value = event.get(field)
            if not _is_nonblank_str(value):
                shown = "missing" if field not in event else _short_repr(value)
                violations.append(
                    f"{event_type} has blank or non-string {field} ({shown}) at {ts_label}"
                )

        # Report-only counters
        if event_type == "agent.begin":
            begins_count += 1
        elif event_type == "agent.end":
            ends_count += 1
            # Check if this end is a straddler (its begin was pre-since)
            agent_id = event.get("agent_id")
            if _is_nonblank_str(agent_id) and agent_id in presince_begin_ids:
                straddler_ends_count += 1
        else:
            internal_stops_count += 1

        if event.get("agent_type") == telemetry_schema.UNKNOWN:
            unknown_agent_type_count += 1
        if (event.get("agent_id") == telemetry_schema.UNKNOWN
                or event.get("session_id") == telemetry_schema.UNKNOWN):
            unknown_ids_count += 1
        if event_type == "agent.internal_stop":
            agent_type = event.get("agent_type")
            typed = _is_nonblank_str(agent_type) and agent_type != telemetry_schema.UNKNOWN
            agent_id = event.get("agent_id")
            matches_begin = _is_nonblank_str(agent_id) and agent_id in begin_ids
            if typed or matches_begin:
                attributable_internal_stops_count += 1

    # Check (b): one-sided begin/end ratio
    begins = begins_count
    ends = ends_count
    if begins < min_begins:
        skipped.append(f"ratio check skipped: {begins} begins < min {min_begins} (--agent-guard-min-begins)")
    elif _exceeds_allowed(ends, begins, tolerance):
        allowed_ceiling = int(begins * (1 + tolerance))
        violations.append(
            f"agent.end outruns agent.begin: {ends} ends vs {begins} begins "
            f"(limit: {allowed_ceiling}, tolerance {tolerance:.2f})"
        )

    report = AgentGuardReport(
        begins=begins_count,
        ends=ends_count,
        internal_stops=internal_stops_count,
        unknown_agent_type=unknown_agent_type_count,
        unknown_ids=unknown_ids_count,
        attributable_internal_stops=attributable_internal_stops_count,
        straddler_ends=straddler_ends_count,
    )
    return AgentGuardResult(violations, skipped, report)


def describe_hook_provenance(home: Path, self_path: Path) -> str:
    """Return one read-only line describing which run-metrics.py the hook target points at.

    Resolves home/.claude/scripts/run-metrics.py with realpath on both sides. Never raises:
    an unreadable target is reported as such. A dangling symlink is reported with its target.
    """
    target = Path(home) / ".claude" / "scripts" / "run-metrics.py"

    # Check if it's a symlink (including dangling ones)
    if os.path.islink(target):
        link_target = os.readlink(target)
        if not os.path.isfile(target):
            return f"Hook target: dangling symlink -> {link_target}"
        # It's a valid symlink to a file; continue to resolve it
    elif not os.path.isfile(target):
        return "Hook target: not installed at ~/.claude/scripts/run-metrics.py"

    resolved = os.path.realpath(target)
    self_resolved = os.path.realpath(self_path)
    if resolved == self_resolved:
        return f"Hook target: {resolved} (this script)"

    line = f"Hook target: {resolved} (differs from this script {self_resolved})"
    try:
        with open(resolved, "r", encoding="utf-8", errors="replace") as f:
            text = f.read(1_000_000)  # Cap read to 1MB to avoid unbounded reads
    except OSError:
        return f"{line} — unreadable, cannot check for agent.internal_stop support"

    if "agent.internal_stop" in text:
        return f"{line} — supports agent.internal_stop"
    return (
        f"{line} — does NOT support agent.internal_stop "
        "(pre-#267 code: re-run /setup-local from main)"
    )


def cmd_diagnose(args):
    """Read the log file, reconcile begin/end pairs, and report match rate and data quality.

    Stages/agents with an "unknown" id are excluded from match-rate accounting, and the
    report includes a per-stage-name match-rate breakdown alongside the overall rate.

    Also runs the agent data guard (check_agent_events) over the window-filtered events,
    with an effective lower bound of max(--agent-guard-since, now - --window-days). Guard
    violations fail diagnose. The hook-provenance line is always printed so that a stale
    hook (pre-#267 code still installed) can be identified.

    Rows whose session_id is in KNOWN_FIXTURE_SESSION_IDS (legacy test-fixture rows, #280) are
    dropped once, after the window filter, so every computation sees the same real-data population.
    The dropped count is always printed.
    """
    log_path = Path(args.log)

    # Read all events from log
    events = []
    if log_path.exists():
        try:
            with open(log_path) as f:
                for line_no, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                        events.append(event)
                    except json.JSONDecodeError:
                        print(f"Warning: skipped unparseable line {line_no} in {log_path}", file=sys.stderr)
        except OSError as e:
            print(f"Error: could not read {log_path}: {e}", file=sys.stderr)
            sys.exit(1)

    # Filter by window (last N days)
    cutoff_timestamp = datetime.now(timezone.utc) - timedelta(days=args.window_days)

    filtered_events = []
    unparseable_timestamp_count = 0
    for event in events:
        ts_str = event.get("timestamp", "")
        ts = _parse_event_timestamp(ts_str)
        if ts is not None and ts >= cutoff_timestamp:
            filtered_events.append(event)
        elif ts is None:
            # Track events with unparseable/naive timestamps at window-filter stage
            unparseable_timestamp_count += 1

    # Drop legacy test-fixture rows (once, after the window filter; see KNOWN_FIXTURE_SESSION_IDS).
    # A non-str session_id (e.g. unhashable) is never a fixture id and must be kept.
    def _is_fixture_row(event):
        sid = event.get("session_id")
        return isinstance(sid, str) and sid in KNOWN_FIXTURE_SESSION_IDS

    real_events = [e for e in filtered_events if not _is_fixture_row(e)]
    excluded_fixture_rows = len(filtered_events) - len(real_events)
    excluded_fixture_ids = sorted({e["session_id"] for e in filtered_events if _is_fixture_row(e)})
    filtered_events = real_events

    # Reconcile begin/end pairs by type and correlating id
    sessions = {}  # session_id -> (begin, end or None)
    commands = {}  # command_id -> (begin, end or None)
    stages = {}    # stage_id -> (begin, end or None)
    agents = {}    # agent_id -> (begin, end or None)

    for event in filtered_events:
        event_type = event.get("event_type", "")

        if event_type == "session.begin":
            sid = event.get("session_id")
            if sid and sid != telemetry_schema.UNKNOWN:
                sessions[sid] = (event, None)
        elif event_type == "session.end":
            sid = event.get("session_id")
            if sid and sid != telemetry_schema.UNKNOWN and sid in sessions:
                sessions[sid] = (sessions[sid][0], event)

        elif event_type == "command.begin":
            cid = event.get("command_id")
            if cid and cid != telemetry_schema.UNKNOWN:
                commands[cid] = (event, None)
        elif event_type == "command.end":
            cid = event.get("command_id")
            if cid and cid != telemetry_schema.UNKNOWN and cid in commands:
                commands[cid] = (commands[cid][0], event)

        elif event_type == "stage.begin":
            sid = event.get("stage_id")
            if sid and sid != telemetry_schema.UNKNOWN:
                stages[sid] = (event, None)
        elif event_type == "stage.end":
            sid = event.get("stage_id")
            if sid and sid != telemetry_schema.UNKNOWN and sid in stages:
                stages[sid] = (stages[sid][0], event)

        elif event_type == "agent.begin":
            aid = event.get("agent_id")
            if aid and aid != telemetry_schema.UNKNOWN:
                agents[aid] = (event, None)
        elif event_type == "agent.end":
            aid = event.get("agent_id")
            if aid and aid != telemetry_schema.UNKNOWN and aid in agents:
                agents[aid] = (agents[aid][0], event)

    # Compute match rates
    all_begin_pairs = [
        (sessions, "session"),
        (commands, "command"),
        (stages, "stage"),
        (agents, "agent"),
    ]

    total_begins = 0
    total_matched = 0
    for mapping, _ in all_begin_pairs:
        for begin, end in mapping.values():
            if begin:
                total_begins += 1
                if end:
                    total_matched += 1

    match_rate = 1.0 if total_begins == 0 else total_matched / total_begins

    # Compute unknown_pct for token fields
    total_token_fields = 0
    unknown_token_fields = 0
    for event in filtered_events:
        tokens = event.get("tokens")
        if tokens and isinstance(tokens, dict):
            for value in tokens.values():
                total_token_fields += 1
                if value == telemetry_schema.UNKNOWN:
                    unknown_token_fields += 1

    unknown_pct = 0.0 if total_token_fields == 0 else unknown_token_fields / total_token_fields

    # Bucket flow step agents (with pre-cutover general-purpose agents in flow sessions)
    flow_bucket = flow_agent_buckets.bucket_flow_agent_rows(
        filtered_events,
        flow_agent_buckets.FLOW_AGENT_CUTOVER_DATE,
        flow_agent_buckets.PROBE_SESSION_IDS,
    )

    # Report
    print(f"Match rate: {match_rate:.1%} ({total_matched}/{total_begins} begin/end pairs matched)")
    print(f"Unknown token fields: {unknown_pct:.1%}")
    print(f"Excluded fixture rows: {excluded_fixture_rows} (known test-fixture session_ids; see ADR-0016)")
    if excluded_fixture_ids:
        # Separate line so the count line above keeps its format; lists which ids were dropped
        # so the drop is auditable (it does not detect a real row reusing a fixture id).
        print(f"Excluded fixture session_ids: {', '.join(excluded_fixture_ids)}")

    # Flow step agents bucket (with probe sessions excluded)
    flow_agent_total = flow_bucket["flow_step_agent_count"] + flow_bucket["pre_cutover_general_purpose_in_flow_count"]
    if flow_agent_total > 0:
        print(f"Flow step agents (cutover date {flow_bucket['cutover_date']}): {flow_bucket['flow_step_agent_count']} flow step agents + {flow_bucket['pre_cutover_general_purpose_in_flow_count']} pre-cutover general-purpose in flow sessions = {flow_agent_total}")
    if flow_bucket["excluded_probe_sessions"] > 0:
        print(f"Excluded probe sessions: {flow_bucket['excluded_probe_sessions']} (Step 2 hermetic probes)")

    # Per-stage match rate breakdown
    stage_name_totals = {}  # stage_name -> [begins, matched]
    for stage_id, (begin, end) in stages.items():
        if not begin:
            continue
        stage_name = begin.get("stage", telemetry_schema.UNKNOWN)
        if stage_name == telemetry_schema.UNKNOWN:
            continue
        if stage_name not in stage_name_totals:
            stage_name_totals[stage_name] = [0, 0]
        stage_name_totals[stage_name][0] += 1
        if end:
            stage_name_totals[stage_name][1] += 1

    if stage_name_totals:
        print("Per-stage match rate:")
        for stage_name in sorted(stage_name_totals):
            begins, matched = stage_name_totals[stage_name]
            rate = 1.0 if begins == 0 else matched / begins
            print(f"  {stage_name}: {rate:.1%} ({matched}/{begins})")

    # Stale vs. recent unmatched begins. A begin with no end yet may just belong to a
    # command/stage that's still running (not a defect) or one whose session was
    # interrupted/abandoned before it could close (a real gap, but not necessarily a bug).
    # Age against STALE_THRESHOLD_HOURS gives a rough split without guessing which.
    now = datetime.now(timezone.utc)
    split = _compute_stale_recent_split(
        all_begin_pairs, now, STALE_THRESHOLD_HOURS
    )
    stale_count, recent_count, unparseable_count = split

    if unparseable_timestamp_count > 0:
        print(
            f"Warning: {unparseable_timestamp_count} event(s) had unparseable/naive timestamps "
            f"and were excluded from this report"
        )

    unmatched_total = total_begins - total_matched
    if unmatched_total:
        print(
            f"Unmatched begins by age: {stale_count} stale (>={STALE_THRESHOLD_HOURS}h old — "
            f"likely abandoned/dropped, not still running), {recent_count} recent "
            f"(<{STALE_THRESHOLD_HOURS}h old — may still be in progress)"
        )
        if unparseable_count > 0:
            print(
                f"  ({unparseable_count} unmatched begin(s) had unparseable timestamps "
                f"and were excluded from the stale/recent split)"
            )

    # Agent data guard (runs on the window-filtered events, so the effective bound is the later
    # of --agent-guard-since and the window cutoff)
    guard_since = max(args.agent_guard_since, cutoff_timestamp)
    guard = check_agent_events(
        filtered_events,
        guard_since,
        args.agent_guard_tolerance,
        args.agent_guard_min_begins,
    )
    print(f"Agent guard: events from {guard_since.isoformat()} onward")
    # Limit violation output to ~10, then print count of remaining
    if len(guard.violations) > 10:
        for violation in guard.violations[:10]:
            print(f"  VIOLATION: {violation}")
        print(f"  ... and {len(guard.violations) - 10} more violations")
    else:
        for violation in guard.violations:
            print(f"  VIOLATION: {violation}")
    for skip in guard.skipped:
        print(f"  Skipped: {skip}")
    print(f"  internal_stop events (report-only): {guard.report.internal_stops}")
    print(f"  unknown agent_type (report-only): {guard.report.unknown_agent_type}")
    print(f"  unknown agent_id/session_id (report-only): {guard.report.unknown_ids}")
    print(f"  attributable internal stops (report-only): {guard.report.attributable_internal_stops}")
    print(f"  straddler ends (report-only): {guard.report.straddler_ends}")
    print(describe_hook_provenance(Path.home(), Path(__file__)))

    # Check thresholds
    passes = match_rate >= 0.95 and unknown_pct < 0.15 and not guard.violations
    if passes:
        # Also check if begins=0 with ends>0 (where ratio check was skipped) and print qualified PASS
        if guard.skipped:
            print("PASS: All thresholds met (ratio check skipped; note that begins=0 with ends>0 passes)")
        else:
            print("PASS: All thresholds met")
        sys.exit(0)
    else:
        print("FAIL: One or more thresholds not met")
        if match_rate < 0.95:
            print(f"  - Match rate {match_rate:.1%} < 95%")
        if unknown_pct >= 0.15:
            print(f"  - Unknown token fields {unknown_pct:.1%} >= 15%")
        if guard.violations:
            print(f"  - Agent guard: {len(guard.violations)} violation(s)")
            print(f"    {describe_hook_provenance(Path.home(), Path(__file__))}")
            print("    hint: if stale hook (pre-#267) detected -> re-run /setup-local from main; if current hook -> real data problems, see docs #143 before adjusting --agent-guard-since")
        sys.exit(1)


def cmd_usage_check(args):
    """Read usage state and report on threshold status.

    Outputs a single line with usage gate status, then a JSON object with all relevant fields.
    Exit code: 0 if DECISION is 'proceed', 10 if 'ask'.
    """
    session_id = args.session_id
    if session_id is None:
        session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", telemetry_schema.UNKNOWN)

    threshold = args.threshold
    state_path = telemetry_schema.session_meta_path(session_id, args.state_dir)

    # Fix 6/13: record the seam check BEFORE reading state for the gate computation below.
    # round1-join mints/resets usage.active_run inside record_seam_checked, and this call's
    # own gate decision must see that fresh baseline — not the pre-reset session-cumulative
    # total — or the very first seam check of a new run would report stale numbers.
    if args.seam != "final":
        _guarded_state_op(
            telemetry_schema.record_seam_checked,
            state_path,
            session_id,
            args.seam,
        )

    state = _guarded_state_op(
        telemetry_schema.read_usage_state,
        state_path,
        session_id,
    )

    if state is None:
        state = {
            "available": False,
            "session_mismatch": False,
            "counted_tokens": 0,
            "is_floor": False,
            "accounted": 0,
            "total_known": 0,
            "last_reported_crossing_at_tokens": None,
            "seams_checked": [],
            "has_unaccounted_no_agent_id": False,
            "leftover_launched_not_accounted": 0,
            "floor_count": 0,
            "last_reported_floor_count": 0,
        }

    if args.mark_reported and state.get("available") and not state.get("session_mismatch"):
        _guarded_state_op(
            telemetry_schema.mark_usage_crossing_reported,
            state_path,
            session_id,
        )
        _guarded_state_op(
            telemetry_schema.mark_floor_reported,
            state_path,
            session_id,
            state.get("floor_count", 0),
        )
        state = _guarded_state_op(
            telemetry_schema.read_usage_state,
            state_path,
            session_id,
        ) or state

    # read_usage_state's "counted_tokens" already folds in unaccounted_no_agent_id_tokens and
    # is relative to the active run's baseline — do not add unaccounted_no_agent_id_tokens again.
    counted_total = state.get("counted_tokens", 0)

    if state.get("session_mismatch"):
        gate_state = "session-mismatch"
    elif not state.get("available"):
        gate_state = "unavailable"
    else:
        gate_state = telemetry_schema.threshold_state(
            counted_total,
            threshold,
            state.get("last_reported_crossing_at_tokens"),
        )

    # Fix 12: latch the non-threshold ask triggers. is_floor alone would re-ask at every
    # seam for the rest of the run; only ask again once floor_count has grown past what was
    # already latched via --mark-reported (i.e. a *new* unparseable/mismatched/leftover agent
    # appeared since the last report). state=unavailable is handled separately below — it is
    # deliberately never an ask (see decision below), so it needs no latch of its own.
    is_floor = state.get("is_floor", False)
    floor_count = state.get("floor_count", 0)
    last_reported_floor_count = state.get("last_reported_floor_count", 0)
    floor_ask = is_floor and floor_count > last_reported_floor_count

    if gate_state == "over-threshold-unreported" or gate_state == "session-mismatch" or floor_ask:
        decision = "ask"
    else:
        # gate_state == "unavailable" is deliberately NOT an ask: an opted-out repo (no
        # install.sh --with-telemetry) or a session that hasn't launched any subagents yet
        # must stay unaffected, per ADR-0016's own "opt-out is unaffected" guarantee. It gets
        # a one-line notice instead (see below), never a blocking DECISION: ask.
        decision = "proceed"

    accounted = state.get("accounted", 0)
    total_known = state.get("total_known", 0)

    if threshold > 0:
        pct = round(100 * counted_total / threshold)
    else:
        pct = 0

    if gate_state == "unavailable":
        counted_str = "n/a"
    else:
        counted_str = f"{counted_total:,}"

    count_label = "counted>=" if is_floor else "counted="

    printed_line = f"USAGE-GATE: seam={args.seam} {count_label}{counted_str} threshold={threshold:,} ({pct}%) agents={accounted}/{total_known} accounted state={gate_state} DECISION: {decision}"

    if args.seam in ("round1-join", "final"):
        printed_line += " (counts input+output+cache_creation; excludes cache_read; upstream token_confidence is always reported as \"low\")"

    if gate_state == "unavailable":
        printed_line += " — no telemetry state found; install with install.sh --with-telemetry, or this session has not produced any subagent activity yet"
    elif gate_state == "session-mismatch":
        printed_line += " — session id mismatch in stored usage state; telemetry is installed but tokens may be misattributed across sessions"
    elif gate_state == "over-threshold-reported":
        last_reported = state.get("last_reported_crossing_at_tokens") or 0
        next_ask_at = last_reported + threshold
        printed_line += f" — already reported at {last_reported:,}; next ask at {next_ask_at:,}"

    print(printed_line)

    json_output = {
        "seam": args.seam,
        "counted_tokens": counted_total if gate_state != "unavailable" else 0,
        "threshold": threshold,
        "pct": pct,
        "accounted": accounted,
        "total_known": total_known,
        "state": gate_state,
        "decision": decision,
        "last_reported_crossing_at_tokens": state.get("last_reported_crossing_at_tokens"),
        "is_floor": is_floor,
    }

    if args.seam == "final":
        seams_checked = state.get("seams_checked", [])
        seams_dict = {}
        for seam_name in ["round1-join", "gate-fix-loop", "pre-fanout", "post-fanout", "pre-round4"]:
            seams_dict[seam_name] = "yes" if seam_name in seams_checked else "no"

        seams_line = "USAGE-GATE-SEAMS: " + " ".join(f"{k}={v}" for k, v in seams_dict.items())
        print(seams_line)
        json_output["seams_checked"] = seams_dict

    print(json.dumps(json_output, sort_keys=True))

    sys.exit(0 if decision == "proceed" else 10)


def cmd_command_id(args):
    """Look up and print the most recently begun command_id for a given command name.

    Returns the command_id on stdout if found, or empty output if not found (not an error).
    This is a read-only operation — it never mutates the state file.
    """
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", telemetry_schema.UNKNOWN)

    if session_id == telemetry_schema.UNKNOWN:
        # No session_id, so no state file to read — exit silently with empty output
        sys.exit(0)

    command_id = _guarded_state_op(
        telemetry_schema.peek_command_id,
        telemetry_schema.state_path(session_id, args.state_dir),
        args.command,
    )

    if command_id is not None:
        print(command_id)

    sys.exit(0)


def _add_findings_and_checks_args(subparser):
    """Add the shared --findings-*/--checks-* optional int flags to a command-end/stage-end subparser."""
    subparser.add_argument("--findings-produced", type=int, default=None, help="Findings produced (optional, where applicable)")
    subparser.add_argument("--findings-accepted", type=int, default=None, help="Findings accepted (optional, where applicable)")
    subparser.add_argument("--findings-unique", type=int, default=None, help="Findings unique to this stage/command (optional, where applicable)")
    subparser.add_argument("--findings-rejected", type=int, default=None, help="Findings rejected (optional, where applicable)")
    subparser.add_argument("--findings-acted-upon", type=int, default=None, help="Findings acted upon (optional, where applicable)")
    subparser.add_argument("--checks-executed", type=int, default=None, help="Checks/tests executed (optional)")
    subparser.add_argument("--checks-passed", type=int, default=None, help="Checks/tests passed (optional)")


def _add_metric_args(subparser):
    """Add the shared --output-artifact-size, --turns, --retries optional int flags to a command-end/stage-end subparser."""
    subparser.add_argument("--output-artifact-size", type=int, default=None, help="Size in bytes of the artifact produced (optional)")
    subparser.add_argument("--turns", type=int, default=None, help="Number of agent turns (optional)")
    subparser.add_argument("--retries", type=int, default=None, help="Number of retries (optional)")


def main():
    parser = argparse.ArgumentParser(
        description="Record telemetry events to the local log.",
    )
    parser.add_argument(
        "--log",
        type=Path,
        default=telemetry_schema.default_log_path(),
        help="Path to telemetry log file (default: ~/.claude/telemetry/events.jsonl)",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=telemetry_schema.default_state_dir(),
        help="Path to state directory for session-scoped IDs (default: ~/.claude/telemetry/state)",
    )

    subparsers = parser.add_subparsers(dest="command", required=True, help="Subcommand")

    # session-begin
    sp_session_begin = subparsers.add_parser("session-begin", help="Record a session.begin event")
    sp_session_begin.set_defaults(func=cmd_session_begin)

    # session-end
    sp_session_end = subparsers.add_parser("session-end", help="Record a session.end event")
    sp_session_end.set_defaults(func=cmd_session_end)

    # agent-begin
    sp_agent_begin = subparsers.add_parser("agent-begin", help="Record an agent.begin event")
    sp_agent_begin.set_defaults(func=cmd_agent_begin)

    # agent-end
    sp_agent_end = subparsers.add_parser("agent-end", help="Record an agent.end event")
    sp_agent_end.set_defaults(func=cmd_agent_end)

    # command-begin
    sp_command_begin = subparsers.add_parser("command-begin", help="Record a command.begin event")
    sp_command_begin.add_argument("--command", required=True, help="Command name")
    sp_command_begin.add_argument("--effort", required=False, default=None, choices=sorted(telemetry_schema.EFFORT_LEVELS), help="Effort level (optional)")
    sp_command_begin.add_argument("--model", required=False, default=None, help="Model tier (optional)")
    sp_command_begin.add_argument("--mode", required=False, default=None, choices=sorted(telemetry_schema.RUN_MODES), help="Run mode (optional)")
    sp_command_begin.add_argument("--reviewer-count", required=False, default=None, type=int, help="Number of reviewers selected (optional)")
    sp_command_begin.add_argument("--resumed-from", required=False, default=None, help="Command ID of the run this run continues (optional)")
    sp_command_begin.set_defaults(func=cmd_command_begin)

    # command-end
    sp_command_end = subparsers.add_parser("command-end", help="Record a command.end event")
    sp_command_end.add_argument("--command-id", required=False, default=None, help="Command ID (from command-begin); optional, resolved from state if omitted")
    sp_command_end.add_argument("--command", required=True, help="Command name")
    sp_command_end.add_argument(
        "--outcome",
        required=True,
        choices=["success", "failure", "interrupted"],
        help="Outcome status",
    )
    sp_command_end.add_argument(
        "--failure-class",
        help="Failure class (required if outcome=failure)",
    )
    _add_findings_and_checks_args(sp_command_end)
    _add_metric_args(sp_command_end)
    sp_command_end.set_defaults(func=cmd_command_end)

    # command-id
    sp_command_id = subparsers.add_parser("command-id", help="Look up the most recently begun command_id for a given command name (read-only)")
    sp_command_id.add_argument("--command", required=True, help="Command name")
    sp_command_id.set_defaults(func=cmd_command_id)

    # stage-begin
    sp_stage_begin = subparsers.add_parser("stage-begin", help="Record a stage.begin event")
    sp_stage_begin.add_argument("--command-id", required=False, default=None, help="Command ID; optional, resolved from state if omitted")
    sp_stage_begin.add_argument("--stage", required=True, help="Stage name")
    sp_stage_begin.set_defaults(func=cmd_stage_begin)

    # stage-end
    sp_stage_end = subparsers.add_parser("stage-end", help="Record a stage.end event")
    sp_stage_end.add_argument("--stage-id", required=False, default=None, help="Stage ID (from stage-begin); optional, resolved from state if omitted")
    sp_stage_end.add_argument("--command-id", required=False, default=None, help="Command ID; optional, resolved from state if omitted")
    sp_stage_end.add_argument("--stage", required=True, help="Stage name")
    sp_stage_end.add_argument(
        "--outcome",
        required=True,
        choices=["success", "failure", "interrupted"],
        help="Outcome status",
    )
    sp_stage_end.add_argument(
        "--failure-class",
        help="Failure class (required if outcome=failure)",
    )
    sp_stage_end.add_argument("--effort", required=False, default=None, choices=sorted(telemetry_schema.EFFORT_LEVELS), help="Effort level (optional)")
    sp_stage_end.add_argument("--model", required=False, default=None, help="Model tier (optional)")
    sp_stage_end.add_argument("--mode", required=False, default=None, choices=sorted(telemetry_schema.RUN_MODES), help="Run mode (optional)")
    sp_stage_end.add_argument("--reviewer-count", required=False, default=None, type=int, help="Number of reviewers selected (optional)")
    _add_findings_and_checks_args(sp_stage_end)
    _add_metric_args(sp_stage_end)
    sp_stage_end.set_defaults(func=cmd_stage_end)

    # diagnose
    sp_diagnose = subparsers.add_parser(
        "diagnose",
        help="Diagnose telemetry log: reconcile pairs and check data quality",
    )
    sp_diagnose.add_argument(
        "--window-days",
        type=int,
        default=30,
        help="Report on events from the last N days (default: 30)",
    )
    sp_diagnose.add_argument(
        "--agent-guard-since",
        type=_aware_timestamp,
        default=AGENT_GUARD_CUTOFF,
        metavar="ISO8601",
        help=f"Agent guard ignores agent events before this timezone-aware ISO-8601 instant "
             f"(default: the #267 cutoff, {AGENT_GUARD_CUTOFF.isoformat()})",
    )
    sp_diagnose.add_argument(
        "--agent-guard-tolerance",
        type=_unit_fraction,
        default=0.05,
        metavar="FLOAT",
        help="Allowed excess of agent.end over agent.begin as a fraction in [0, 1] (default: 0.05)",
    )
    sp_diagnose.add_argument(
        "--agent-guard-min-begins",
        type=_positive_int,
        default=20,
        metavar="N",
        help="Skip the begin/end ratio check below this many agent.begin events (default: 20; set via --agent-guard-min-begins)",
    )
    sp_diagnose.set_defaults(func=cmd_diagnose)

    # usage-check
    sp_usage_check = subparsers.add_parser(
        "usage-check",
        help="Check token usage against threshold",
    )
    sp_usage_check.add_argument(
        "--seam",
        required=True,
        choices=["round1-join", "gate-fix-loop", "pre-fanout", "post-fanout", "pre-round4", "final"],
        help="Gating seam name",
    )
    sp_usage_check.add_argument(
        "--threshold",
        type=int,
        default=telemetry_schema.USAGE_GATE_DEFAULT_THRESHOLD,
        help=f"Token threshold (default: {telemetry_schema.USAGE_GATE_DEFAULT_THRESHOLD})",
    )
    sp_usage_check.add_argument(
        "--session-id",
        default=None,
        help="Session ID (default: from CLAUDE_CODE_SESSION_ID env or 'unknown')",
    )
    sp_usage_check.add_argument(
        "--mark-reported",
        action="store_true",
        help="Mark the crossing as reported",
    )
    sp_usage_check.set_defaults(func=cmd_usage_check)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
