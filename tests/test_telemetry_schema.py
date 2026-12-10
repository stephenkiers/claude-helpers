#!/usr/bin/env python3
"""
Test suite for telemetry_schema.py.

Covers: event building and validation, token normalization, metric fields,
outcome helpers, and atomic file append.

Run with: python3 tests/test_telemetry_schema.py
"""

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Add parent/scripts to path so we can import telemetry_schema
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import telemetry_schema

from _test_harness import Harness, REPO_ROOT
from _tempdirs import temp_dir  # noqa: E402


def test_invalid_event_type():
    """build_event rejects an invalid event_type."""
    try:
        telemetry_schema.build_event(
            "invalid.type",
            session_id="123",
            timestamp="2026-08-26T12:00:00Z",
        )
        return False, "should have raised ValueError"
    except ValueError as e:
        return "invalid" in str(e).lower(), f"got: {e}"


def test_missing_session_id():
    """build_event rejects missing session_id."""
    try:
        telemetry_schema.build_event(
            "session.begin",
            session_id="",
            timestamp="2026-08-26T12:00:00Z",
        )
        return False, "should have raised ValueError for empty session_id"
    except ValueError as e:
        return "session_id" in str(e).lower(), f"got: {e}"


def test_missing_timestamp():
    """build_event rejects missing timestamp."""
    try:
        telemetry_schema.build_event(
            "session.begin",
            session_id="123",
            timestamp="",
        )
        return False, "should have raised ValueError for empty timestamp"
    except ValueError as e:
        return "timestamp" in str(e).lower(), f"got: {e}"


def test_tokens_filled_with_unknown():
    """build_event fills missing token keys with UNKNOWN."""
    event = telemetry_schema.build_event(
        "command.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        tokens={"input": 100},  # missing output, cache_read, cache_creation
    )
    tokens = event.get("tokens", {})
    return (
        tokens.get("input") == 100
        and tokens.get("output") == telemetry_schema.UNKNOWN
        and tokens.get("cache_read") == telemetry_schema.UNKNOWN
        and tokens.get("cache_creation") == telemetry_schema.UNKNOWN
    ), f"got tokens: {tokens}"


def test_metric_fields_default_to_unknown():
    """Metric fields (turns, elapsed_seconds, etc.) default to 'unknown' string."""
    event = telemetry_schema.build_event(
        "command.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
    )
    return (
        event.get("turns") == telemetry_schema.UNKNOWN
        and event.get("elapsed_seconds") == telemetry_schema.UNKNOWN
        and event.get("retries") == telemetry_schema.UNKNOWN
        and event.get("peak_concurrency") == telemetry_schema.UNKNOWN
        and event.get("transcript_size") == telemetry_schema.UNKNOWN
        and event.get("output_artifact_size") == telemetry_schema.UNKNOWN
    ), f"got event: {event}"


def test_optional_fields_omitted_when_none():
    """Optional fields are omitted from output when None."""
    event = telemetry_schema.build_event(
        "session.begin",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        command_id=None,
        stage_id=None,
        repo=None,
    )
    return (
        "command_id" not in event
        and "stage_id" not in event
        and "repo" not in event
    ), f"got event keys: {event.keys()}"


def test_outcome_success():
    """outcome_success returns correct dict."""
    outcome = telemetry_schema.outcome_success()
    return outcome == {"status": "success"}, f"got: {outcome}"


def test_outcome_failure_valid():
    """outcome_failure accepts valid failure class."""
    outcome = telemetry_schema.outcome_failure("timeout")
    return outcome == {"status": "failure", "class": "timeout"}, f"got: {outcome}"


def test_outcome_failure_invalid():
    """outcome_failure rejects invalid failure class."""
    try:
        telemetry_schema.outcome_failure("invalid_class")
        return False, "should have raised ValueError"
    except ValueError:
        return True, ""


def test_outcome_interrupted():
    """outcome_interrupted returns correct dict."""
    outcome = telemetry_schema.outcome_interrupted()
    return outcome == {"status": "interrupted"}, f"got: {outcome}"


def test_validate_well_formed_event():
    """validate_event returns empty list for well-formed event."""
    event = telemetry_schema.build_event(
        "session.begin",
        session_id="abc123",
        timestamp="2026-08-26T12:00:00Z",
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"got errors: {errors}"


def test_validate_missing_schema_version():
    """validate_event catches missing schema_version."""
    event = {"event_type": "session.begin", "timestamp": "2026-08-26T12:00:00Z", "session_id": "123"}
    errors = telemetry_schema.validate_event(event)
    return any("schema_version" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_bad_event_type():
    """validate_event catches invalid event_type."""
    event = telemetry_schema.build_event(
        "session.begin",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
    )
    event["event_type"] = "invalid.type"
    errors = telemetry_schema.validate_event(event)
    return any("event_type" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_unparseable_timestamp():
    """validate_event catches unparseable timestamp."""
    event = telemetry_schema.build_event(
        "session.begin",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
    )
    event["timestamp"] = "not-a-timestamp"
    errors = telemetry_schema.validate_event(event)
    return any("timestamp" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_timestamp_with_trailing_z():
    """validate_event accepts timestamp with trailing Z."""
    event = telemetry_schema.build_event(
        "session.begin",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"got errors: {errors}"


def test_validate_missing_session_id():
    """validate_event catches missing session_id."""
    event = {
        "schema_version": telemetry_schema.SCHEMA_VERSION,
        "event_type": "session.begin",
        "timestamp": "2026-08-26T12:00:00Z",
    }
    errors = telemetry_schema.validate_event(event)
    return any("session_id" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_bad_outcome_status():
    """validate_event catches invalid outcome.status."""
    event = telemetry_schema.build_event(
        "command.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        outcome={"status": "invalid_status"},
    )
    errors = telemetry_schema.validate_event(event)
    return any("status" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_failure_missing_class():
    """validate_event catches failure outcome without class."""
    event = telemetry_schema.build_event(
        "command.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        outcome={"status": "failure"},  # missing 'class'
    )
    errors = telemetry_schema.validate_event(event)
    return any("class" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_failure_bad_class():
    """validate_event catches invalid failure class."""
    event = telemetry_schema.build_event(
        "command.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        outcome={"status": "failure", "class": "invalid_class"},
    )
    errors = telemetry_schema.validate_event(event)
    return any("class" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_findings_accepts_valid_keys():
    """validate_event accepts a findings dict with only allowlisted, non-negative int keys."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings={"produced": 5, "accepted": 3, "unique": 2, "rejected": 1, "acted_upon": 1},
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"got errors: {errors}"


def test_validate_findings_rejects_unknown_key():
    """validate_event catches a findings key outside the allowlist."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings={"bogus_key": 1},
    )
    errors = telemetry_schema.validate_event(event)
    return any("findings" in e.lower() and "key" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_findings_rejects_negative_value():
    """validate_event catches a negative findings count."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings={"produced": -1},
    )
    errors = telemetry_schema.validate_event(event)
    return any("findings" in e.lower() and "non-negative" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_checks_accepts_valid_keys():
    """validate_event accepts a checks dict with only allowlisted, non-negative int keys."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks={"executed": 10, "passed": 9},
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"got errors: {errors}"


def test_validate_checks_rejects_non_int_value():
    """validate_event catches a non-int checks value."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks={"executed": "unknown"},
    )
    errors = telemetry_schema.validate_event(event)
    return any("checks" in e.lower() and "non-negative" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_findings_rejects_non_int_value():
    """validate_event catches a non-int findings value."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings={"produced": "unknown"},
    )
    errors = telemetry_schema.validate_event(event)
    return any("findings" in e.lower() and "non-negative" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_checks_rejects_unknown_key():
    """validate_event catches a checks key outside the allowlist."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks={"bogus_key": 1},
    )
    errors = telemetry_schema.validate_event(event)
    return any("checks" in e.lower() and "key" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_checks_rejects_negative_value():
    """validate_event catches a negative checks count."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks={"executed": -1},
    )
    errors = telemetry_schema.validate_event(event)
    return any("checks" in e.lower() and "non-negative" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_findings_rejects_bool_value():
    """validate_event catches a bool findings value (even though bool is technically an int subclass)."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings={"produced": True},
    )
    errors = telemetry_schema.validate_event(event)
    return any("findings" in e.lower() and "non-negative" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_checks_rejects_bool_value():
    """validate_event catches a bool checks value (even though bool is technically an int subclass)."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks={"executed": True},
    )
    errors = telemetry_schema.validate_event(event)
    return any("checks" in e.lower() and "non-negative" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_findings_rejects_non_dict_value():
    """validate_event rejects a non-dict findings value (e.g. string)."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings="not-a-dict",
    )
    errors = telemetry_schema.validate_event(event)
    return any("must be a dict" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_checks_rejects_non_dict_value():
    """validate_event rejects a non-dict checks value (e.g. list)."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks=["not", "a", "dict"],
    )
    errors = telemetry_schema.validate_event(event)
    return any("must be a dict" in e.lower() for e in errors), f"got errors: {errors}"


def test_append_event_creates_file():
    """append_event creates the log file and appends one line."""
    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = Path(tmpdir) / "test.jsonl"
        event = telemetry_schema.build_event(
            "session.begin",
            session_id="123",
            timestamp="2026-08-26T12:00:00Z",
        )
        telemetry_schema.append_event(log_path, event)

        # Check file exists and contains one line
        if not log_path.exists():
            return False, "log file was not created"

        with open(log_path) as f:
            lines = f.readlines()

        if len(lines) != 1:
            return False, f"expected 1 line, got {len(lines)}"

        # Parse the line
        try:
            parsed = json.loads(lines[0].strip())
            if parsed.get("session_id") != "123":
                return False, "session_id not found in line"
            return True, ""
        except json.JSONDecodeError as e:
            return False, f"line is not valid JSON: {e}"


def test_append_event_appends_multiple():
    """append_event appends to existing file, doesn't overwrite."""
    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = Path(tmpdir) / "test.jsonl"

        # Append first event
        event1 = telemetry_schema.build_event(
            "session.begin",
            session_id="111",
            timestamp="2026-08-26T12:00:00Z",
        )
        telemetry_schema.append_event(log_path, event1)

        # Append second event
        event2 = telemetry_schema.build_event(
            "session.end",
            session_id="111",
            timestamp="2026-08-26T12:01:00Z",
        )
        telemetry_schema.append_event(log_path, event2)

        # Check file has two lines
        with open(log_path) as f:
            lines = f.readlines()

        if len(lines) != 2:
            return False, f"expected 2 lines, got {len(lines)}"

        # Parse both lines
        try:
            parsed1 = json.loads(lines[0].strip())
            parsed2 = json.loads(lines[1].strip())
            if parsed1.get("event_type") != "session.begin":
                return False, "first event type wrong"
            if parsed2.get("event_type") != "session.end":
                return False, "second event type wrong"
            return True, ""
        except json.JSONDecodeError as e:
            return False, f"line is not valid JSON: {e}"


def _append_events_worker(log_path_str, n, worker_id):
    """Subprocess-of-a-Process target: append n events, each independently locked."""
    import telemetry_schema as ts  # re-import in the child process

    for i in range(n):
        event = ts.build_event(
            "agent.begin",
            session_id=f"worker-{worker_id}",
            timestamp="2026-08-26T12:00:00Z",
            agent_id=f"{worker_id}-{i}",
        )
        ts.append_event(log_path_str, event)


def test_append_event_concurrent_writers():
    """append_event under real concurrent processes never interleaves/corrupts lines.

    Spawns several OS processes hammering the same log file simultaneously and verifies
    every line is still valid, complete JSON and the total line count matches exactly —
    the failure mode flock guards against is two writers' bytes landing interleaved on
    the same line, which would show up as a JSON parse error or a missing line.
    """
    import multiprocessing

    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = Path(tmpdir) / "concurrent.jsonl"
        n_workers = 6
        n_per_worker = 25

        procs = [
            multiprocessing.Process(
                target=_append_events_worker, args=(str(log_path), n_per_worker, w)
            )
            for w in range(n_workers)
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=30)

        if any(p.exitcode != 0 for p in procs):
            return False, f"a worker process failed: exitcodes={[p.exitcode for p in procs]}"

        if not log_path.exists():
            return False, "log file was never created"

        with open(log_path) as f:
            lines = [line for line in f.readlines() if line.strip()]

        expected = n_workers * n_per_worker
        if len(lines) != expected:
            return False, f"expected {expected} lines, got {len(lines)} (lost/merged writes)"

        seen_agent_ids = set()
        for i, line in enumerate(lines):
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError as e:
                return False, f"line {i} is corrupted/interleaved JSON: {e!r} :: {line!r}"
            seen_agent_ids.add(parsed.get("agent_id"))

        if len(seen_agent_ids) != expected:
            return False, f"expected {expected} unique agent_ids, got {len(seen_agent_ids)}"

        return True, ""


def test_default_log_path():
    """default_log_path returns a Path in ~/.claude/telemetry/events.jsonl."""
    path = telemetry_schema.default_log_path()
    path_str = str(path)
    return (
        ".claude" in path_str and "telemetry" in path_str and "events.jsonl" in path_str
    ), f"got path: {path_str}"


def test_append_event_validates_before_write():
    """append_event calls validate_event and raises ValueError for invalid events."""
    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = Path(tmpdir) / "test.jsonl"

        # Build an invalid event (missing session_id)
        invalid_event = {
            "schema_version": telemetry_schema.SCHEMA_VERSION,
            "event_type": "session.begin",
            "timestamp": "2026-08-26T12:00:00Z",
            # Missing session_id!
        }

        try:
            telemetry_schema.append_event(log_path, invalid_event)
            return False, "should have raised ValueError for invalid event"
        except ValueError as e:
            return True, f"correctly raised ValueError: {e}"


def test_append_event_creates_file_mode_0600():
    """append_event creates log file at mode 0600, not 0644."""
    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = Path(tmpdir) / "test.jsonl"
        event = telemetry_schema.build_event(
            "session.begin",
            session_id="test123",
            timestamp="2026-08-26T12:00:00Z",
        )
        telemetry_schema.append_event(log_path, event)

        if not log_path.exists():
            return False, "log file not created"

        file_mode = stat.S_IMODE(log_path.stat().st_mode)
        expected_mode = 0o600

        if file_mode != expected_mode:
            return False, f"expected mode 0o{expected_mode:03o}, got 0o{file_mode:03o}"

        return True, ""


def test_append_event_creates_parent_dir_mode_0700():
    """append_event creates parent directory at mode 0700 when it doesn't exist."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a path where the parent dir doesn't exist yet
        parent_path = Path(tmpdir) / "new_dir"
        log_path = parent_path / "test.jsonl"

        event = telemetry_schema.build_event(
            "session.begin",
            session_id="test123",
            timestamp="2026-08-26T12:00:00Z",
        )
        telemetry_schema.append_event(log_path, event)

        if not parent_path.exists():
            return False, "parent directory not created"

        if not parent_path.is_dir():
            return False, "parent path is not a directory"

        dir_mode = stat.S_IMODE(parent_path.stat().st_mode)
        expected_mode = 0o700

        if dir_mode != expected_mode:
            return False, f"expected parent mode 0o{expected_mode:03o}, got 0o{dir_mode:03o}"

        return True, ""


def test_append_event_preserves_existing_parent_permissions():
    """append_event does NOT modify parent directory permissions if it already exists."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create parent dir with explicit mode
        parent_path = Path(tmpdir) / "existing_dir"
        parent_path.mkdir(mode=0o755)
        original_mode = stat.S_IMODE(parent_path.stat().st_mode)

        log_path = parent_path / "test.jsonl"
        event = telemetry_schema.build_event(
            "session.begin",
            session_id="test123",
            timestamp="2026-08-26T12:00:00Z",
        )
        telemetry_schema.append_event(log_path, event)

        new_mode = stat.S_IMODE(parent_path.stat().st_mode)

        if new_mode != original_mode:
            return False, f"parent mode changed from 0o{original_mode:03o} to 0o{new_mode:03o}"

        return True, ""


def test_append_event_to_existing_common_dir():
    """append_event works when pointing to an existing directory like /tmp without crashing."""
    # Parallel-safe (run_all.py runs suites concurrently): a unique dir per call, not a fixed name
    # under the shared temp dir, so a peer suite cannot race this one's unlink/rmdir.
    tmpbase = Path(temp_dir(prefix=".test-append-existing-"))

    log_path = tmpbase / "test.jsonl"
    try:
        event = telemetry_schema.build_event(
            "session.begin",
            session_id="test123",
            timestamp="2026-08-26T12:00:00Z",
        )

        # This should NOT crash or fail permission-wise
        telemetry_schema.append_event(log_path, event)

        if not log_path.exists():
            return False, "log file not created in existing dir"

        return True, ""
    except Exception as e:
        return False, f"unexpected exception: {e}"
    finally:
        if log_path.exists():
            log_path.unlink()
        if tmpbase.exists():
            tmpbase.rmdir()


def test_load_and_update_state_round_trip():
    """load_and_update_state performs correct read-modify-write (multiple mutations)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_path = Path(tmpdir) / "state.json"

        # First write
        def first_mutation(state):
            state["key1"] = "value1"
            return state
        result1 = telemetry_schema.load_and_update_state(state_path, first_mutation)

        if result1.get("key1") != "value1":
            return False, f"first mutation didn't persist: {result1}"

        # Second write (should preserve key1)
        def second_mutation(state):
            state["key2"] = "value2"
            return state
        result2 = telemetry_schema.load_and_update_state(state_path, second_mutation)

        if result2.get("key1") != "value1" or result2.get("key2") != "value2":
            return False, f"second mutation lost first key: {result2}"

        return True, ""


def test_load_and_update_state_missing_file():
    """load_and_update_state on missing file creates it with mutated content."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_path = Path(tmpdir) / "new_state.json"

        if state_path.exists():
            return False, "state file should not exist yet"

        def init(state):
            state["initialized"] = True
            return state
        result = telemetry_schema.load_and_update_state(state_path, init)

        if not state_path.exists():
            return False, "state file was not created"

        if not result.get("initialized"):
            return False, f"mutation not applied: {result}"

        return True, ""


def test_load_and_update_state_corrupt_file():
    """load_and_update_state on corrupt JSON treats it as empty dict."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_path = Path(tmpdir) / "corrupt.json"

        # Write corrupt JSON
        with open(state_path, "w") as f:
            f.write("{ invalid json }")

        def mutate(state):
            state["recovered"] = True
            return state
        result = telemetry_schema.load_and_update_state(state_path, mutate)

        if not result.get("recovered"):
            return False, f"recovery from corrupt failed: {result}"

        # Verify file now contains valid JSON
        with open(state_path) as f:
            content = json.loads(f.read())
        if not content.get("recovered"):
            return False, "file was not updated with valid JSON"

        return True, ""


def test_prune_stale_state_removes_old_files():
    """prune_stale_state removes files older than cutoff."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)

        # Create an old file (2 days old)
        old_file = state_dir / "old_session.json"
        old_file.write_text("{}")
        os.utime(old_file, (0, 0))  # Set mtime to epoch

        # Create a fresh file
        fresh_file = state_dir / "fresh_session.json"
        fresh_file.write_text("{}")

        # Prune with 24h cutoff
        telemetry_schema.prune_stale_state(state_dir, max_age_seconds=86400)

        if old_file.exists():
            return False, "old file was not pruned"
        if not fresh_file.exists():
            return False, "fresh file was deleted"

        return True, ""


def test_prune_stale_state_nonexistent_dir():
    """prune_stale_state handles nonexistent directory gracefully."""
    nonexistent = Path("/tmp/.definitely-not-real-dir-" + str(uuid.uuid4()))
    try:
        # Should not raise
        telemetry_schema.prune_stale_state(nonexistent)
        return True, ""
    except Exception as e:
        return False, f"prune_stale_state raised on missing dir: {e}"


def test_prune_boundary_just_past_cutoff():
    """prune_stale_state: file at (now - max_age - 1) is pruned."""
    import time
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)

        # Create file and set mtime to (now - 24h - 1 second)
        file_path = state_dir / "just_past.json"
        file_path.write_text("{}")
        now = time.time()
        old_mtime = now - 86400 - 1
        os.utime(file_path, (old_mtime, old_mtime))

        # Prune with 24h cutoff
        telemetry_schema.prune_stale_state(state_dir, max_age_seconds=86400)

        if file_path.exists():
            return False, "file at (now - 24h - 1) should be pruned"

        return True, ""


def test_prune_boundary_before_cutoff():
    """prune_stale_state: file at (now - max_age + 60) survives."""
    import time
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)

        # Create file and set mtime to (now - 24h + 60 seconds)
        file_path = state_dir / "still_fresh.json"
        file_path.write_text("{}")
        now = time.time()
        ok_mtime = now - 86400 + 60
        os.utime(file_path, (ok_mtime, ok_mtime))

        # Prune with 24h cutoff
        telemetry_schema.prune_stale_state(state_dir, max_age_seconds=86400)

        if not file_path.exists():
            return False, "file at (now - 24h + 60) should survive"

        return True, ""


def test_build_event_state_mismatch_field():
    """build_event includes state_mismatch field when provided (non-None)."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="s1",
        timestamp="2026-08-26T12:00:00Z",
        state_mismatch=True,
    )
    if not event.get("state_mismatch"):
        return False, f"state_mismatch not in event: {event}"
    return True, ""


def test_build_event_state_mismatch_omitted_when_none():
    """build_event omits state_mismatch when None."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="s1",
        timestamp="2026-08-26T12:00:00Z",
        state_mismatch=None,
    )
    if "state_mismatch" in event:
        return False, f"state_mismatch should be omitted when None, but found in: {event}"
    return True, ""


def test_validate_event_rejects_empty_command_id():
    """validate_event rejects command_id that is an empty string."""
    event = telemetry_schema.build_event(
        "command.begin",
        session_id="s1",
        timestamp="2026-08-26T12:00:00Z",
        command_id="c1",
    )
    # Manually set to empty string
    event["command_id"] = ""
    errors = telemetry_schema.validate_event(event)
    if not any("command_id" in e.lower() and "empty" in e.lower() for e in errors):
        return False, f"should reject empty command_id, got errors: {errors}"
    return True, ""


def test_validate_event_rejects_empty_stage_id():
    """validate_event rejects stage_id that is an empty string."""
    event = telemetry_schema.build_event(
        "stage.begin",
        session_id="s1",
        timestamp="2026-08-26T12:00:00Z",
        stage_id="st1",
    )
    # Manually set to empty string
    event["stage_id"] = ""
    errors = telemetry_schema.validate_event(event)
    if not any("stage_id" in e.lower() and "empty" in e.lower() for e in errors):
        return False, f"should reject empty stage_id, got errors: {errors}"
    return True, ""


def test_validate_event_accepts_unknown_as_id():
    """validate_event accepts command_id='unknown' and stage_id='unknown'."""
    event = telemetry_schema.build_event(
        "command.begin",
        session_id="s1",
        timestamp="2026-08-26T12:00:00Z",
        command_id="unknown",
        stage_id="unknown",
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"should accept 'unknown' as ID, got errors: {errors}"


def test_default_state_dir():
    """default_state_dir returns a path under ~/.claude/telemetry/state/."""
    state_dir = telemetry_schema.default_state_dir()
    state_dir_str = str(state_dir)
    has_claude = ".claude" in state_dir_str
    has_telemetry = "telemetry" in state_dir_str
    has_state = "state" in state_dir_str
    return (
        has_claude and has_telemetry and has_state
    ), f"got path: {state_dir_str}"


def test_state_path_format():
    """state_path(session_id, state_dir) returns correct path format."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"

        result = telemetry_schema.state_path(session_id, state_dir)
        result_str = str(result)

        # Should be in the state_dir
        if not str(result).startswith(str(state_dir)):
            return False, f"path not under state_dir: {result_str}"

        # Should include the session_id with .json extension
        if session_id not in result_str or not result_str.endswith(".json"):
            return False, f"path doesn't match expected format: {result_str}"

        return True, ""


def test_state_path_isolation():
    """state_path returns different paths for different session_ids."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)

        path1 = telemetry_schema.state_path("session-1", state_dir)
        path2 = telemetry_schema.state_path("session-2", state_dir)

        if path1 == path2:
            return False, "same path for different session_ids"

        if not str(path1).endswith("session-1.json"):
            return False, f"path1 format wrong: {path1}"

        if not str(path2).endswith("session-2.json"):
            return False, f"path2 format wrong: {path2}"

        return True, ""


def test_load_and_update_state_with_locking():
    """load_and_update_state safely preserves state across interleaved reads/writes."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        state_path = Path(tmpdir) / "state.json"

        # Simulate a scenario where state is read, modified, and written multiple times
        # This tests that the lock protects against interleaved access patterns

        def set_field(key, value):
            def mutator(state):
                state[key] = value
                return state
            return mutator

        # First: initialize with command_id and stage_id
        result1 = telemetry_schema.load_and_update_state(
            state_path, set_field("command_id", "c123")
        )
        if result1.get("command_id") != "c123":
            return False, "first write failed"

        # Second: add stage_id
        result2 = telemetry_schema.load_and_update_state(
            state_path, set_field("stage_id", "st456")
        )
        if result2.get("command_id") != "c123" or result2.get("stage_id") != "st456":
            return False, "second write lost previous state"

        # Third: clear stage_id but keep command_id
        def clear_stage(state):
            state["stage_id"] = None
            state["stage"] = None
            return state

        result3 = telemetry_schema.load_and_update_state(state_path, clear_stage)
        if result3.get("command_id") != "c123":
            return False, "clearing stage fields lost command_id"
        if result3.get("stage_id") is not None:
            return False, "stage_id should be None"

        # Fourth: verify final state by reading from disk
        with open(state_path) as f:
            final = json.loads(f.read())

        if final.get("command_id") != "c123" or final.get("stage_id") is not None:
            return False, f"final state incorrect: {final}"

        return True, ""


def test_findings_counts_typeddict_importable():
    """FindingsCounts TypedDict can be imported and has correct annotations."""
    fc = telemetry_schema.FindingsCounts
    annotations = getattr(fc, '__annotations__', {})
    expected_keys = {'produced', 'accepted', 'unique', 'rejected', 'acted_upon'}
    if set(annotations.keys()) != expected_keys:
        return False, f"expected keys {expected_keys}, got {set(annotations.keys())}"
    # Check all values are int type
    if not all(v is int for v in annotations.values()):
        return False, f"not all annotations are int: {annotations}"
    return True, ""


def test_checks_counts_typeddict_importable():
    """ChecksCounts TypedDict can be imported and has correct annotations."""
    cc = telemetry_schema.ChecksCounts
    annotations = getattr(cc, '__annotations__', {})
    expected_keys = {'executed', 'passed'}
    if set(annotations.keys()) != expected_keys:
        return False, f"expected keys {expected_keys}, got {set(annotations.keys())}"
    # Check all values are int type
    if not all(v is int for v in annotations.values()):
        return False, f"not all annotations are int: {annotations}"
    return True, ""


def test_findings_counts_typeddict_has_optional_keys():
    """FindingsCounts TypedDict has no required keys (__total__=False)."""
    fc = telemetry_schema.FindingsCounts
    # For non-total TypedDict, all keys should be optional
    required = getattr(fc, '__required_keys__', frozenset())
    if len(required) > 0:
        return False, f"FindingsCounts has required keys: {required}"
    return True, ""


def test_checks_counts_typeddict_has_optional_keys():
    """ChecksCounts TypedDict has no required keys (__total__=False)."""
    cc = telemetry_schema.ChecksCounts
    # For non-total TypedDict, all keys should be optional
    required = getattr(cc, '__required_keys__', frozenset())
    if len(required) > 0:
        return False, f"ChecksCounts has required keys: {required}"
    return True, ""


def test_validate_findings_accepts_subset_of_keys():
    """validate_event accepts findings dict with only a subset of allowed keys."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings={"produced": 5, "rejected": 1},  # Only 2 of 5 keys
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"should accept subset of findings keys, got errors: {errors}"


def test_validate_findings_accepts_single_key():
    """validate_event accepts findings dict with just one key."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings={"produced": 10},  # Only one key
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"should accept single findings key, got errors: {errors}"


def test_validate_findings_accepts_empty_dict():
    """validate_event accepts empty findings dict."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings={},  # Empty dict
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"should accept empty findings dict, got errors: {errors}"


def test_validate_checks_accepts_subset_of_keys():
    """validate_event accepts checks dict with only a subset of allowed keys."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks={"executed": 10},  # Only 'executed', no 'passed'
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"should accept subset of checks keys, got errors: {errors}"


def test_validate_checks_accepts_single_key():
    """validate_event accepts checks dict with just one key (passed)."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks={"passed": 9},  # Only 'passed'
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"should accept single checks key, got errors: {errors}"


def test_validate_checks_accepts_empty_dict():
    """validate_event accepts empty checks dict."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks={},  # Empty dict
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"should accept empty checks dict, got errors: {errors}"


def test_validate_findings_accepts_zero_value():
    """validate_event accepts findings with zero value (boundary case)."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings={"produced": 0},
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"should accept zero value in findings, got errors: {errors}"


def test_validate_checks_accepts_zero_value():
    """validate_event accepts checks with zero value (boundary case)."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks={"executed": 0, "passed": 0},
    )
    errors = telemetry_schema.validate_event(event)
    return errors == [], f"should accept zero value in checks, got errors: {errors}"


def test_validate_findings_rejects_mixed_valid_and_invalid_keys():
    """validate_event rejects findings dict with both valid and invalid keys."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        findings={"produced": 5, "invalid_key": 1},  # One valid, one invalid
    )
    errors = telemetry_schema.validate_event(event)
    return any("findings" in e.lower() for e in errors), f"should reject mixed valid/invalid keys, got errors: {errors}"


def test_validate_checks_rejects_mixed_valid_and_invalid_keys():
    """validate_event rejects checks dict with both valid and invalid keys."""
    event = telemetry_schema.build_event(
        "stage.end",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        checks={"executed": 10, "invalid_key": 1},  # One valid, one invalid
    )
    errors = telemetry_schema.validate_event(event)
    return any("checks" in e.lower() for e in errors), f"should reject mixed valid/invalid keys, got errors: {errors}"


def test_validate_findings_all_valid_keys():
    """validate_event accepts findings dict when each valid key is tested individually."""
    valid_keys = ["produced", "accepted", "unique", "rejected", "acted_upon"]
    for key in valid_keys:
        event = telemetry_schema.build_event(
            "stage.end",
            session_id="123",
            timestamp="2026-08-26T12:00:00Z",
            findings={key: 1},
        )
        errors = telemetry_schema.validate_event(event)
        if errors:
            return False, f"key '{key}' should be valid but got errors: {errors}"
    return True, ""


def test_validate_checks_all_valid_keys():
    """validate_event accepts checks dict when each valid key is tested individually."""
    valid_keys = ["executed", "passed"]
    for key in valid_keys:
        event = telemetry_schema.build_event(
            "stage.end",
            session_id="123",
            timestamp="2026-08-26T12:00:00Z",
            checks={key: 1},
        )
        errors = telemetry_schema.validate_event(event)
        if errors:
            return False, f"key '{key}' should be valid but got errors: {errors}"
    return True, ""


# ============================================================================
# Session/Agent state management tests (new in this pass)
# ============================================================================


def test_init_session_state_stores_session_id_and_began_at():
    """init_session_state stores both session_id and session_began_at."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        began_at = "2026-08-26T12:00:00Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, began_at)

        # Read file back
        with open(state_path) as f:
            state = json.loads(f.read())

        if state.get("session_id") != session_id:
            return False, f"session_id not stored correctly: {state}"
        if state.get("session_began_at") != began_at:
            return False, f"session_began_at not stored correctly: {state}"

        return True, ""


def test_init_session_state_preserves_agents_on_repeat_call():
    """init_session_state preserves existing agents dict on repeat calls."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        began_at1 = "2026-08-26T12:00:00Z"
        began_at2 = "2026-08-26T12:05:00Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)

        # First call
        telemetry_schema.init_session_state(state_path, session_id, began_at1)

        # Manually add an agent entry to the state file
        def add_agent(state):
            if "agents" not in state:
                state["agents"] = {}
            state["agents"]["agent-1"] = {"session_id": session_id, "began_at": "2026-08-26T12:00:30Z"}
            return state

        telemetry_schema.load_and_update_state(state_path, add_agent)

        # Second call (repeat) with different began_at
        telemetry_schema.init_session_state(state_path, session_id, began_at2)

        # Read file back
        with open(state_path) as f:
            state = json.loads(f.read())

        # Check that session_began_at was updated to began_at2
        if state.get("session_began_at") != began_at2:
            return False, f"session_began_at not updated: {state}"

        # Check that agents dict was preserved
        if "agents" not in state or "agent-1" not in state.get("agents", {}):
            return False, f"agents dict not preserved on repeat call: {state}"

        if state["agents"]["agent-1"].get("began_at") != "2026-08-26T12:00:30Z":
            return False, f"agent entry was modified: {state}"

        return True, ""


def test_resolve_and_clear_session_began_at_returns_when_session_id_matches():
    """resolve_and_clear_session_began_at returns began_at when session_id matches."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        began_at = "2026-08-26T12:00:00Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, began_at)

        # Call resolve_and_clear with matching session_id
        result = telemetry_schema.resolve_and_clear_session_began_at(state_path, session_id)

        if result != began_at:
            return False, f"expected {began_at}, got {result}"

        return True, ""


def test_resolve_and_clear_session_began_at_returns_none_on_mismatch():
    """resolve_and_clear_session_began_at returns None when session_id doesn't match."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        other_session_id = "test-session-456"
        began_at = "2026-08-26T12:00:00Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, began_at)

        # Call resolve_and_clear with mismatched session_id
        result = telemetry_schema.resolve_and_clear_session_began_at(state_path, other_session_id)

        if result is not None:
            return False, f"expected None on mismatch, got {result}"

        return True, ""


def test_resolve_and_clear_session_began_at_deletes_file_on_match():
    """resolve_and_clear_session_began_at deletes the entire file on session_id match."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        began_at = "2026-08-26T12:00:00Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, began_at)

        if not state_path.exists():
            return False, "state file should exist before resolve_and_clear"

        # Call resolve_and_clear with matching session_id
        telemetry_schema.resolve_and_clear_session_began_at(state_path, session_id)

        if state_path.exists():
            return False, "state file should be deleted after resolve_and_clear with matching session_id"

        return True, ""


def test_resolve_and_clear_session_began_at_leaves_file_untouched_on_mismatch():
    """resolve_and_clear_session_began_at leaves file untouched when session_id doesn't match."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        other_session_id = "test-session-456"
        began_at = "2026-08-26T12:00:00Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, began_at)

        # Call resolve_and_clear with mismatched session_id
        telemetry_schema.resolve_and_clear_session_began_at(state_path, other_session_id)

        # File should still exist
        if not state_path.exists():
            return False, "file should still exist on session_id mismatch"

        # Content should be unchanged
        with open(state_path) as f:
            state = json.loads(f.read())

        if state.get("session_id") != session_id or state.get("session_began_at") != began_at:
            return False, f"file content changed on mismatch: {state}"

        return True, ""


def test_resolve_and_clear_session_began_at_sweeps_agents_on_delete():
    """resolve_and_clear_session_began_at deletes orphaned agent entries when deleting the file."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        began_at = "2026-08-26T12:00:00Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, began_at)

        # Add some agent entries
        def add_agents(state):
            if "agents" not in state:
                state["agents"] = {}
            state["agents"]["agent-1"] = {"session_id": session_id, "began_at": "2026-08-26T12:00:30Z"}
            state["agents"]["agent-2"] = {"session_id": session_id, "began_at": "2026-08-26T12:00:45Z"}
            return state

        telemetry_schema.load_and_update_state(state_path, add_agents)

        # Verify agents exist before deletion
        with open(state_path) as f:
            state = json.loads(f.read())
        if len(state.get("agents", {})) != 2:
            return False, f"agents not stored: {state}"

        # Call resolve_and_clear
        telemetry_schema.resolve_and_clear_session_began_at(state_path, session_id)

        # File should be deleted entirely (no agents left behind)
        if state_path.exists():
            return False, "file should be deleted, including all agent entries"

        return True, ""


def test_record_agent_began_at_stores_with_session_id():
    """record_agent_began_at stores agent entry with session_id."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        agent_id = "agent-1"
        began_at = "2026-08-26T12:00:30Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)

        # Initialize session state first
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        # Record agent
        telemetry_schema.record_agent_began_at(state_path, session_id, agent_id, began_at)

        # Read file back
        with open(state_path) as f:
            state = json.loads(f.read())

        if "agents" not in state or agent_id not in state["agents"]:
            return False, f"agent not stored: {state}"

        agent_entry = state["agents"][agent_id]
        if agent_entry.get("session_id") != session_id:
            return False, f"agent session_id not stored: {agent_entry}"
        if agent_entry.get("began_at") != began_at:
            return False, f"agent began_at not stored: {agent_entry}"

        return True, ""


def test_record_agent_began_at_overwrites_on_repeat():
    """record_agent_began_at overwrites on repeat calls for same agent_id."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        agent_id = "agent-1"
        began_at1 = "2026-08-26T12:00:30Z"
        began_at2 = "2026-08-26T12:00:45Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)

        # Initialize session state
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        # Record agent first time
        telemetry_schema.record_agent_began_at(state_path, session_id, agent_id, began_at1)

        # Record agent second time with different began_at
        telemetry_schema.record_agent_began_at(state_path, session_id, agent_id, began_at2)

        # Read file back
        with open(state_path) as f:
            state = json.loads(f.read())

        agent_entry = state["agents"][agent_id]
        if agent_entry.get("began_at") != began_at2:
            return False, f"agent began_at not updated on repeat: {agent_entry}"

        # Should still have session_id
        if agent_entry.get("session_id") != session_id:
            return False, f"agent session_id lost on repeat: {agent_entry}"

        return True, ""


def test_resolve_and_clear_agent_began_at_returns_when_session_id_matches():
    """resolve_and_clear_agent_began_at returns began_at when session_id matches."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        agent_id = "agent-1"
        began_at = "2026-08-26T12:00:30Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)

        # Initialize session and record agent
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")
        telemetry_schema.record_agent_began_at(state_path, session_id, agent_id, began_at)

        # Call resolve_and_clear with matching session_id
        result = telemetry_schema.resolve_and_clear_agent_began_at(state_path, session_id, agent_id)

        if result != began_at:
            return False, f"expected {began_at}, got {result}"

        return True, ""


def test_resolve_and_clear_agent_began_at_returns_none_on_session_mismatch():
    """resolve_and_clear_agent_began_at returns None when session_id doesn't match."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        other_session_id = "test-session-456"
        agent_id = "agent-1"
        began_at = "2026-08-26T12:00:30Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)

        # Initialize session and record agent
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")
        telemetry_schema.record_agent_began_at(state_path, session_id, agent_id, began_at)

        # Call resolve_and_clear with mismatched session_id
        result = telemetry_schema.resolve_and_clear_agent_began_at(state_path, other_session_id, agent_id)

        if result is not None:
            return False, f"expected None on session mismatch, got {result}"

        return True, ""


def test_resolve_and_clear_agent_began_at_pops_even_on_mismatch():
    """resolve_and_clear_agent_began_at removes agent entry even when session_id doesn't match."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        other_session_id = "test-session-456"
        agent_id = "agent-1"
        began_at = "2026-08-26T12:00:30Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)

        # Initialize session and record agent
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")
        telemetry_schema.record_agent_began_at(state_path, session_id, agent_id, began_at)

        # Verify agent exists
        with open(state_path) as f:
            state = json.loads(f.read())
        if agent_id not in state.get("agents", {}):
            return False, "agent should exist before resolve_and_clear"

        # Call resolve_and_clear with mismatched session_id
        telemetry_schema.resolve_and_clear_agent_began_at(state_path, other_session_id, agent_id)

        # Agent should be removed even though session_id didn't match
        with open(state_path) as f:
            state = json.loads(f.read())

        if agent_id in state.get("agents", {}):
            return False, f"agent should be popped on resolve_and_clear even with session mismatch: {state}"

        return True, ""


def test_resolve_and_clear_agent_began_at_handles_old_format_string():
    """resolve_and_clear_agent_began_at treats old-format string entries as no-match and pops them."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        agent_id = "agent-1"

        state_path = telemetry_schema.state_path(session_id, state_dir)

        # Initialize session
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        # Manually create an old-format string entry (simulating pre-change code)
        def add_old_format_agent(state):
            if "agents" not in state:
                state["agents"] = {}
            # Old format: just a string, not a dict
            state["agents"][agent_id] = "2026-08-26T12:00:30Z"
            return state

        telemetry_schema.load_and_update_state(state_path, add_old_format_agent)

        # Verify old format exists
        with open(state_path) as f:
            state = json.loads(f.read())
        if not isinstance(state["agents"][agent_id], str):
            return False, f"old format not set up correctly: {state}"

        # Call resolve_and_clear - should return None (no match for old format)
        result = telemetry_schema.resolve_and_clear_agent_began_at(state_path, session_id, agent_id)

        if result is not None:
            return False, f"old-format string should be treated as no-match, but got: {result}"

        # Entry should still be popped
        with open(state_path) as f:
            state = json.loads(f.read())

        if agent_id in state.get("agents", {}):
            return False, f"old-format string entry should be popped: {state}"

        return True, ""


def test_init_session_state_on_uninitialized_file():
    """init_session_state creates file with session_id and began_at on first call."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "test-session-123"
        began_at = "2026-08-26T12:00:00Z"

        state_path = telemetry_schema.state_path(session_id, state_dir)

        # File doesn't exist yet
        if state_path.exists():
            return False, "state file should not exist yet"

        # Call init_session_state
        telemetry_schema.init_session_state(state_path, session_id, began_at)

        # Read file back
        with open(state_path) as f:
            state = json.loads(f.read())

        # Should have session_id and session_began_at
        if state.get("session_id") != session_id:
            return False, f"session_id not stored: {state}"
        if state.get("session_began_at") != began_at:
            return False, f"session_began_at not stored: {state}"

        return True, ""


def test_parse_transcript_tokens_extracts_usage():
    """parse_transcript_tokens extracts token usage from transcript."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"
        lines = [
            {"type": "assistant", "message": {"id": "msg_1", "usage": {"input_tokens": 100, "output_tokens": 50}}},
            {"type": "assistant", "message": {"id": "msg_2", "usage": {"input_tokens": 75, "output_tokens": 25}}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)
        if result["turns"] != 2:
            return False, f"expected 2 turns, got {result['turns']}"
        tokens = result["tokens"]
        if tokens["input"] != 175 or tokens["output"] != 75:
            return False, f"token sum wrong: {tokens}"
        return True, ""


def test_parse_transcript_tokens_dedup_by_message_id():
    """parse_transcript_tokens deduplicates by message.id, keeping last."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"
        lines = [
            {"type": "assistant", "message": {"id": "msg_1", "usage": {"input_tokens": 100, "output_tokens": 10}}},
            {"type": "assistant", "message": {"id": "msg_1", "usage": {"input_tokens": 100, "output_tokens": 20}}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)
        if result["turns"] != 1:
            return False, f"expected 1 turn (deduped), got {result['turns']}"
        if result["tokens"]["output"] != 20:
            return False, f"expected last output_tokens=20, got {result['tokens']['output']}"
        return True, ""


def test_parse_transcript_tokens_unknown_on_missing_key():
    """parse_transcript_tokens returns 'unknown' for token keys never seen."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"
        lines = [
            {"type": "assistant", "message": {"id": "msg_1", "usage": {"input_tokens": 100}}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)
        tokens = result["tokens"]
        if tokens["input"] != 100:
            return False, f"input not 100: {tokens}"
        if tokens["output"] != telemetry_schema.UNKNOWN:
            return False, f"output should be unknown: {tokens}"
        if tokens["cache_creation"] != telemetry_schema.UNKNOWN:
            return False, f"cache_creation should be unknown: {tokens}"
        return True, ""


def test_parse_transcript_tokens_unfinalized_id_detected():
    """parse_transcript_tokens detects unfinalized ids with stop_reason=None."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"
        thinking_text = "this is thinking"
        text_text = "this is text"
        tool_input = {"command": "ls -la", "description": "list"}

        lines = [
            {"type": "assistant", "message": {"id": "msg_u", "usage": {"input_tokens": 10, "output_tokens": 5}, "content": [{"type": "thinking", "thinking": thinking_text, "signature": "sig"}]}},
            {"type": "assistant", "message": {"id": "msg_u", "usage": {"input_tokens": 10, "output_tokens": 5}, "content": [{"type": "text", "text": text_text}]}},
            {"type": "assistant", "message": {"id": "msg_u", "usage": {"input_tokens": 10, "output_tokens": 5}, "stop_reason": None, "content": [{"type": "tool_use", "id": "t", "name": "n", "input": tool_input}]}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)

        if result.get("unfinalized_messages") != 1:
            return False, f"expected unfinalized_messages=1, got {result.get('unfinalized_messages')}"
        if result.get("unfinalized_output_tokens_recorded") != 5:
            return False, f"expected unfinalized_output_tokens=5, got {result.get('unfinalized_output_tokens_recorded')}"

        expected_chars = len(thinking_text) + len(text_text) + len(json.dumps(tool_input))
        if result.get("unfinalized_content_chars") != expected_chars:
            return False, f"expected unfinalized_content_chars={expected_chars}, got {result.get('unfinalized_content_chars')}"

        if result["tokens"]["output"] != 5:
            return False, f"expected tokens.output=5, got {result['tokens']['output']}"
        if result["turns"] != 1:
            return False, f"expected turns=1, got {result['turns']}"

        return True, ""


def test_parse_transcript_tokens_finalized_id_not_counted():
    """parse_transcript_tokens does not count finalized ids (stop_reason != None)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"
        thinking_text = "thinking"
        text_text = "text"
        tool_input = {"command": "ls", "description": "list"}

        lines = [
            {"type": "assistant", "message": {"id": "msg_f", "usage": {"input_tokens": 10, "output_tokens": 5}, "content": [{"type": "thinking", "thinking": thinking_text, "signature": "sig"}]}},
            {"type": "assistant", "message": {"id": "msg_f", "usage": {"input_tokens": 10, "output_tokens": 5}, "content": [{"type": "text", "text": text_text}]}},
            {"type": "assistant", "message": {"id": "msg_f", "usage": {"input_tokens": 10, "output_tokens": 5}, "stop_reason": "tool_use", "content": [{"type": "tool_use", "id": "t", "name": "n", "input": tool_input}]}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)

        if result.get("unfinalized_messages") != 0:
            return False, f"expected unfinalized_messages=0, got {result.get('unfinalized_messages')}"
        if result.get("unfinalized_output_tokens_recorded") != 0:
            return False, f"expected unfinalized_output_tokens=0, got {result.get('unfinalized_output_tokens_recorded')}"
        if result.get("unfinalized_content_chars") != 0:
            return False, f"expected unfinalized_content_chars=0, got {result.get('unfinalized_content_chars')}"
        if result["tokens"]["output"] != 5:
            return False, f"expected tokens.output=5, got {result['tokens']['output']}"

        return True, ""


def test_parse_transcript_tokens_mixed_file():
    """parse_transcript_tokens handles mixed finalized and unfinalized ids."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"
        finalized_text = "finalized"
        tool_input = {"action": "execute"}

        lines = [
            {"type": "assistant", "message": {"id": "msg_final", "usage": {"input_tokens": 100, "output_tokens": 40}, "stop_reason": "end_turn", "content": [{"type": "text", "text": finalized_text}]}},
            {"type": "assistant", "message": {"id": "msg_unfin", "usage": {"input_tokens": 50, "output_tokens": 3}, "stop_reason": None, "content": [{"type": "tool_use", "id": "t2", "name": "cmd", "input": tool_input}]}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)

        if result.get("unfinalized_messages") != 1:
            return False, f"expected unfinalized_messages=1, got {result.get('unfinalized_messages')}"
        if result.get("unfinalized_output_tokens_recorded") != 3:
            return False, f"expected unfinalized_output_tokens=3, got {result.get('unfinalized_output_tokens_recorded')}"
        if result.get("unfinalized_content_chars") != len(json.dumps(tool_input)):
            return False, f"expected unfinalized_content_chars={len(json.dumps(tool_input))}, got {result.get('unfinalized_content_chars')}"
        if result["tokens"]["output"] != 43:
            return False, f"expected tokens.output=43, got {result['tokens']['output']}"
        if result["turns"] != 2:
            return False, f"expected turns=2, got {result['turns']}"

        return True, ""


def test_parse_transcript_tokens_absent_stop_reason_not_counted():
    """parse_transcript_tokens does not count ids without stop_reason key."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"
        text_content = "content"

        lines = [
            {"type": "assistant", "message": {"id": "msg_no_key", "usage": {"input_tokens": 50, "output_tokens": 25}, "content": [{"type": "text", "text": text_content}]}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)

        if result.get("unfinalized_messages") != 0:
            return False, f"expected unfinalized_messages=0, got {result.get('unfinalized_messages')}"
        if result.get("unfinalized_output_tokens_recorded") != 0:
            return False, f"expected unfinalized_output_tokens=0, got {result.get('unfinalized_output_tokens_recorded')}"
        if result.get("unfinalized_content_chars") != 0:
            return False, f"expected unfinalized_content_chars=0, got {result.get('unfinalized_content_chars')}"

        return True, ""


def test_parse_transcript_tokens_fields_always_present():
    """parse_transcript_tokens always returns the three new fields as 0 or values."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"

        lines = [
            {"type": "user", "message": {"id": "u1", "content": "test"}},
            {"type": "cost-state", "modelUsage": {}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)

        if "unfinalized_messages" not in result:
            return False, "unfinalized_messages not in result"
        if "unfinalized_output_tokens_recorded" not in result:
            return False, "unfinalized_output_tokens_recorded not in result"
        if "unfinalized_content_chars" not in result:
            return False, "unfinalized_content_chars not in result"

        if result.get("unfinalized_messages") != 0:
            return False, f"expected unfinalized_messages=0, got {result.get('unfinalized_messages')}"
        if result.get("unfinalized_output_tokens_recorded") != 0:
            return False, f"expected unfinalized_output_tokens_recorded=0, got {result.get('unfinalized_output_tokens_recorded')}"
        if result.get("unfinalized_content_chars") != 0:
            return False, f"expected unfinalized_content_chars=0, got {result.get('unfinalized_content_chars')}"

        return True, ""


def test_parse_transcript_tokens_malformed_content_no_raise():
    """parse_transcript_tokens does not raise on malformed content blocks."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"

        lines = [
            {"type": "assistant", "message": {"id": "msg_m", "usage": {"input_tokens": 10, "output_tokens": 5}, "stop_reason": None, "content": "a plain string"}},
            {"type": "assistant", "message": {"id": "msg_m", "usage": {"input_tokens": 10, "output_tokens": 5}, "stop_reason": None, "content": [42, "str"]}},
            {"type": "assistant", "message": {"id": "msg_m", "usage": {"input_tokens": 10, "output_tokens": 5}, "stop_reason": None, "content": [{"type": "tool_use", "id": "t", "name": "n"}]}},
            {"type": "assistant", "message": {"id": "msg_m", "usage": {"input_tokens": 10, "output_tokens": 5}, "stop_reason": None, "content": [{"type": "text", "text": 123}]}},
            {"type": "assistant", "message": {"id": "msg_m", "usage": {"input_tokens": 10, "output_tokens": 5}, "stop_reason": None, "content": [{"type": "text", "text": "ok"}]}},
            # Non-dict usage on an unfinalized id must be tolerated as {} (no AttributeError).
            {"type": "assistant", "message": {"id": "msg_lu", "usage": [], "stop_reason": None, "content": [{"type": "text", "text": "zzz"}]}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        try:
            result = telemetry_schema.parse_transcript_tokens(transcript_path)
        except Exception as e:
            return False, f"should not raise, but raised {type(e).__name__}: {e}"

        if result.get("unfinalized_messages") != 2:
            return False, f"expected unfinalized_messages=2, got {result.get('unfinalized_messages')}"
        if result.get("unfinalized_content_chars") != 5:
            return False, f"expected unfinalized_content_chars=5 (2 from 'ok' + 3 from 'zzz'), got {result.get('unfinalized_content_chars')}"
        if result["tokens"]["output"] != 5:
            return False, f"expected tokens.output=5 (list usage on msg_lu contributes nothing), got {result['tokens']['output']}"

        return True, ""


def test_parse_transcript_tokens_bool_output_tokens_not_summed():
    """parse_transcript_tokens ignores bool output_tokens on unfinalized ids."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"

        lines = [
            {"type": "assistant", "message": {"id": "msg_b", "usage": {"input_tokens": 1, "output_tokens": True}, "stop_reason": None, "content": []}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        try:
            result = telemetry_schema.parse_transcript_tokens(transcript_path)
        except Exception as e:
            return False, f"should not raise, but raised {type(e).__name__}: {e}"

        if result.get("unfinalized_messages") != 1:
            return False, f"expected unfinalized_messages=1, got {result.get('unfinalized_messages')}"
        if result.get("unfinalized_output_tokens_recorded") != 0:
            return False, f"expected unfinalized_output_tokens_recorded=0, got {result.get('unfinalized_output_tokens_recorded')}"
        # The headline tokens loop sums output_tokens with plain +=, so bool True counts as 1 there.
        # This is deliberate and unchanged; only the unfinalized accounting rejects bool.
        if result["tokens"]["output"] != 1:
            return False, f"expected tokens.output=1 (headline loop sums True as int), got {result['tokens']['output']}"

        return True, ""


def test_parse_transcript_tokens_return_contract_unchanged():
    """parse_transcript_tokens preserves all previously existing fields."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"
        lines = [
            {"type": "assistant", "message": {"id": "msg_1", "usage": {"input_tokens": 100, "output_tokens": 10}}},
            {"type": "assistant", "message": {"id": "msg_2", "usage": {"input_tokens": 75, "output_tokens": 25}}},
            {"type": "cost-state", "modelUsage": {"inputTokens": 175, "outputTokens": 35}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)

        if "tokens" not in result:
            return False, "tokens not in result"
        if "turns" not in result:
            return False, "turns not in result"
        if "lines_parsed" not in result:
            return False, "lines_parsed not in result"
        if "lines_skipped" not in result:
            return False, "lines_skipped not in result"
        if "cost_state" not in result:
            return False, "cost_state not in result"
        if "first_assistant_event" not in result:
            return False, "first_assistant_event not in result"

        if result["turns"] != 2:
            return False, f"expected turns=2, got {result['turns']}"
        if result["tokens"]["input"] != 175:
            return False, f"expected tokens.input=175, got {result['tokens']['input']}"
        if result["tokens"]["output"] != 35:
            return False, f"expected tokens.output=35, got {result['tokens']['output']}"

        return True, ""


def test_parse_transcript_tokens_null_then_finalized_not_counted():
    """An id is unfinalized only if its LAST line has stop_reason=None; earlier nulls don't count."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"

        lines = [
            {"type": "assistant", "message": {"id": "msg_nf", "usage": {"input_tokens": 1, "output_tokens": 3}, "stop_reason": None, "content": [{"type": "text", "text": "a"}]}},
            {"type": "assistant", "message": {"id": "msg_nf", "usage": {"input_tokens": 1, "output_tokens": 3}, "stop_reason": None, "content": [{"type": "text", "text": "bb"}]}},
            {"type": "assistant", "message": {"id": "msg_nf", "usage": {"input_tokens": 1, "output_tokens": 3}, "stop_reason": "end_turn", "content": [{"type": "text", "text": "ccc"}]}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)

        if result.get("unfinalized_messages") != 0:
            return False, f"expected unfinalized_messages=0, got {result.get('unfinalized_messages')}"
        if result.get("unfinalized_output_tokens_recorded") != 0:
            return False, f"expected unfinalized_output_tokens_recorded=0, got {result.get('unfinalized_output_tokens_recorded')}"
        if result.get("unfinalized_content_chars") != 0:
            return False, f"expected unfinalized_content_chars=0, got {result.get('unfinalized_content_chars')}"

        return True, ""


def test_parse_transcript_tokens_finalized_then_null_counted():
    """An id whose LAST line has stop_reason=None is unfinalized; chars sum ALL of its lines."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"

        lines = [
            {"type": "assistant", "message": {"id": "msg_fn", "usage": {"input_tokens": 1, "output_tokens": 0}, "stop_reason": "end_turn", "content": [{"type": "text", "text": "xx"}]}},
            {"type": "assistant", "message": {"id": "msg_fn", "usage": {"input_tokens": 1, "output_tokens": 7}, "stop_reason": None, "content": [{"type": "text", "text": "yyy"}]}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        result = telemetry_schema.parse_transcript_tokens(transcript_path)

        if result.get("unfinalized_messages") != 1:
            return False, f"expected unfinalized_messages=1, got {result.get('unfinalized_messages')}"
        if result.get("unfinalized_output_tokens_recorded") != 7:
            return False, f"expected unfinalized_output_tokens_recorded=7, got {result.get('unfinalized_output_tokens_recorded')}"
        if result.get("unfinalized_content_chars") != 5:
            return False, f"expected unfinalized_content_chars=5 (2 + 3 across all lines), got {result.get('unfinalized_content_chars')}"

        return True, ""


def test_parse_transcript_tokens_all_unparseable_raises():
    """parse_transcript_tokens raises ValueError when no line is parseable JSON."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"

        with open(transcript_path, "w") as f:
            f.write("not json {\n")
            f.write("{{{\n")
            f.write("}\n")

        try:
            telemetry_schema.parse_transcript_tokens(transcript_path)
        except ValueError:
            return True, ""
        except Exception as e:
            return False, f"expected ValueError, got {type(e).__name__}: {e}"

        return False, "expected ValueError for all-unparseable file, but parse_transcript_tokens returned normally"


def test_content_chars_direct_contract():
    """_content_chars never raises; malformed blocks contribute 0 and the rest are summed."""
    expected_mixed = 2 + len(json.dumps({"k": "v"}))
    cases = [
        ({"content": "a string"}, 0, "non-list content (string)"),
        ({"content": None}, 0, "non-list content (None)"),
        ({}, 0, "missing content key"),
        ({"content": [{"type": "tool_use", "id": "t", "name": "n", "input": {"s": set()}}]}, 0,
         "tool_use input not JSON-serializable"),
        ({"content": [
            {"type": "text", "text": "ab"},
            42,
            {"type": "thinking", "thinking": 5},
            {"type": "tool_use", "id": "t", "name": "n", "input": {"k": "v"}},
        ]}, expected_mixed, "malformed blocks mixed with well-formed blocks"),
    ]
    for message, expected, label in cases:
        try:
            got = telemetry_schema._content_chars(message)
        except Exception as e:
            return False, f"{label}: raised {type(e).__name__}: {e}"
        if got != expected:
            return False, f"{label}: expected {expected}, got {got}"

    return True, ""


def test_content_chars_codepoints_thinking_and_ascii_escapes():
    """_content_chars counts codepoints for text, thinking text, and tool_use JSON with ASCII escapes."""
    # Test 1: text block counts raw codepoints (not UTF-8 bytes)
    # "héllo😀" = h + é + l + l + o + 😀 = 6 codepoints
    got = telemetry_schema._content_chars({"content": [{"type": "text", "text": "héllo\U0001F600"}]})
    if got != 6:
        return False, f"text 'héllo😀' should be 6 codepoints, got {got}"

    # Test 2: thinking block counts its thinking text
    got = telemetry_schema._content_chars({"content": [{"type": "thinking", "thinking": "abcd"}]})
    if got != 4:
        return False, f"thinking 'abcd' should be 4, got {got}"

    # Test 3: tool_use counts len(json.dumps(input)) with ASCII escaping
    # json.dumps({"k": "é"}) = '{"k": "\\u00e9"}' = 15 chars
    inp = {"k": "é"}
    expected = len(json.dumps(inp))  # 15
    got = telemetry_schema._content_chars({"content": [{"type": "tool_use", "id": "t1", "name": "x", "input": inp}]})
    if got != expected:
        return False, f"tool_use input json should be {expected}, got {got}"

    # Test 4: mixed blocks from test 5.7 of the spec
    # ab (2) + tool_use (8) + c (1) = 11
    got = telemetry_schema._content_chars({"content": [
        {"type": "text", "text": "ab"},
        {"type": "tool_use", "id": "t4", "name": "x", "input": {"a": 1}},
        {"type": "thinking", "thinking": "c"},
    ]})
    expected = 2 + len(json.dumps({"a": 1})) + 1
    if got != expected:
        return False, f"mixed blocks should sum per type ({expected}), got {got}"

    return True, ""


def test_transcript_parse_result_declares_documented_keys():
    """TranscriptParseResult TypedDict declares exactly the 9 documented keys."""
    expected_keys = {
        "tokens", "turns", "lines_parsed", "lines_skipped", "cost_state",
        "first_assistant_event", "unfinalized_messages",
        "unfinalized_output_tokens_recorded", "unfinalized_content_chars",
    }
    try:
        rtd = telemetry_schema.TranscriptParseResult
        ann = set(getattr(rtd, "__annotations__", {}).keys())
        if ann != expected_keys:
            return False, f"missing={expected_keys - ann} extra={ann - expected_keys}"
        return True, ""
    except Exception as e:
        return False, f"raised {type(e).__name__}: {e}"


def test_parse_transcript_tokens_last_cost_state_wins():
    """parse_transcript_tokens selects the last cost-state line verbatim."""
    with tempfile.TemporaryDirectory() as tmpdir:
        p = Path(tmpdir) / "transcript.jsonl"
        lines = [
            {"type": "cost-state", "modelUsage": {"outputTokens": 1}},
            {"type": "assistant", "message": {"id": "msg_i", "stop_reason": "end_turn", "usage": {"output_tokens": 4}}},
            {"type": "cost-state", "modelUsage": {"outputTokens": 9}},
        ]
        p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

        try:
            r = telemetry_schema.parse_transcript_tokens(p)
            if r["cost_state"] != {"type": "cost-state", "modelUsage": {"outputTokens": 9}}:
                return False, f"expected last cost-state to win, got {r['cost_state']}"
            return True, ""
        except Exception as e:
            return False, f"raised {type(e).__name__}: {e}"


def test_transcript_metrics_cli_emits_keys():
    """CLI parse command emits the three unfinalized keys in JSON output."""
    with tempfile.TemporaryDirectory() as tmpdir:
        transcript_path = Path(tmpdir) / "transcript.jsonl"
        thinking_text = "thinking content"
        text_text = "text content"
        tool_input = {"command": "test", "arg": "value"}

        lines = [
            {"type": "assistant", "message": {"id": "msg_1", "usage": {"input_tokens": 20, "output_tokens": 8}, "content": [{"type": "thinking", "thinking": thinking_text, "signature": "sig"}]}},
            {"type": "assistant", "message": {"id": "msg_1", "usage": {"input_tokens": 20, "output_tokens": 8}, "content": [{"type": "text", "text": text_text}]}},
            {"type": "assistant", "message": {"id": "msg_1", "usage": {"input_tokens": 20, "output_tokens": 8}, "stop_reason": None, "content": [{"type": "tool_use", "id": "t3", "name": "cmd", "input": tool_input}]}},
        ]
        with open(transcript_path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")

        script_path = Path(__file__).resolve().parent.parent / "scripts" / "claude-transcript-metrics.py"
        proc = subprocess.run([sys.executable, str(script_path), "parse", "--transcript", str(transcript_path)], capture_output=True, text=True)

        if proc.returncode != 0:
            return False, f"CLI failed with returncode {proc.returncode}: {proc.stderr}"

        try:
            output = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            return False, f"CLI output is not valid JSON: {e} :: {proc.stdout}"

        if "unfinalized_messages" not in output:
            return False, f"unfinalized_messages not in output: {output}"
        if "unfinalized_output_tokens_recorded" not in output:
            return False, f"unfinalized_output_tokens_recorded not in output: {output}"
        if "unfinalized_content_chars" not in output:
            return False, f"unfinalized_content_chars not in output: {output}"
        if "token_confidence" not in output:
            return False, f"token_confidence not in output: {output}"

        expected_chars = len(thinking_text) + len(text_text) + len(json.dumps(tool_input))
        if output.get("unfinalized_messages") != 1:
            return False, f"expected unfinalized_messages=1, got {output.get('unfinalized_messages')}"
        if output.get("unfinalized_output_tokens_recorded") != 8:
            return False, f"expected unfinalized_output_tokens_recorded=8, got {output.get('unfinalized_output_tokens_recorded')}"
        if output.get("unfinalized_content_chars") != expected_chars:
            return False, f"expected unfinalized_content_chars={expected_chars}, got {output.get('unfinalized_content_chars')}"
        if output.get("token_confidence") != "low":
            return False, f"expected token_confidence='low', got {output.get('token_confidence')}"

        return True, ""


def test_counted_tokens_sums_three_keys():
    """counted_tokens sums input, output, cache_creation."""
    tokens = {"input": 100, "output": 50, "cache_creation": 30, "cache_read": 999}
    result = telemetry_schema.counted_tokens(tokens)
    if result != 180:
        return False, f"expected 180 (100+50+30), got {result}"
    return True, ""


def test_counted_tokens_returns_none_on_unknown():
    """counted_tokens returns None if any of the three keys is 'unknown'."""
    tokens = {"input": 100, "output": telemetry_schema.UNKNOWN, "cache_creation": 30}
    result = telemetry_schema.counted_tokens(tokens)
    if result is not None:
        return False, f"expected None, got {result}"
    return True, ""


def test_counted_tokens_excludes_cache_read():
    """counted_tokens does not include cache_read in sum."""
    tokens = {"input": 100, "output": 50, "cache_creation": 30, "cache_read": 1000}
    result = telemetry_schema.counted_tokens(tokens)
    if result != 180:
        return False, f"cache_read should be excluded, got {result}"
    return True, ""


def test_record_agent_usage_folds_tokens():
    """record_agent_usage folds counted tokens into usage.counted_tokens."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"
        agent_id = "a1"

        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        tokens = {"input": 100, "output": 50, "cache_creation": 25, "cache_read": 0}
        telemetry_schema.record_agent_usage(
            state_path, session_id, agent_id,
            tokens=tokens, token_confidence="low", status="counted", recorded_at="2026-08-26T12:00:30Z"
        )

        with open(state_path) as f:
            state = json.loads(f.read())

        if state.get("usage", {}).get("counted_tokens") != 175:
            return False, f"counted_tokens should be 175, got {state.get('usage', {}).get('counted_tokens')}"
        return True, ""


def test_record_agent_usage_idempotent_on_repeat():
    """record_agent_usage is idempotent for repeated agent_id (first call wins)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"
        agent_id = "a1"

        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        tokens1 = {"input": 100, "output": 50, "cache_creation": 25, "cache_read": 0}
        telemetry_schema.record_agent_usage(
            state_path, session_id, agent_id,
            tokens=tokens1, token_confidence="low", status="counted", recorded_at="2026-08-26T12:00:30Z"
        )

        tokens2 = {"input": 200, "output": 100, "cache_creation": 50, "cache_read": 0}
        telemetry_schema.record_agent_usage(
            state_path, session_id, agent_id,
            tokens=tokens2, token_confidence="low", status="counted", recorded_at="2026-08-26T12:00:45Z"
        )

        with open(state_path) as f:
            state = json.loads(f.read())

        if state.get("usage", {}).get("counted_tokens") != 175:
            return False, f"should keep first value 175, got {state.get('usage', {}).get('counted_tokens')}"
        return True, ""


def test_record_agent_usage_session_mismatch_guard():
    """record_agent_usage refuses to fold tokens on session_id mismatch."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"
        other_session_id = "s456"
        agent_id = "a1"

        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        tokens = {"input": 100, "output": 50, "cache_creation": 25, "cache_read": 0}
        telemetry_schema.record_agent_usage(
            state_path, session_id, agent_id,
            tokens=tokens, token_confidence="low", status="counted", recorded_at="2026-08-26T12:00:30Z"
        )

        tokens2 = {"input": 200, "output": 100, "cache_creation": 50, "cache_read": 0}
        telemetry_schema.record_agent_usage(
            state_path, other_session_id, "a2",
            tokens=tokens2, token_confidence="low", status="counted", recorded_at="2026-08-26T12:00:45Z"
        )

        with open(state_path) as f:
            state = json.loads(f.read())

        if state.get("usage", {}).get("counted_tokens") != 175:
            return False, f"should not fold mismatched tokens, got {state.get('usage', {}).get('counted_tokens')}"

        agents = state.get("usage", {}).get("agents", {})
        if "a2" in agents and agents["a2"].get("status") != "session-mismatch":
            return False, f"a2 should have status=session-mismatch, got {agents['a2']}"
        return True, ""


def test_record_agent_usage_unknown_agent_id():
    """record_agent_usage for agent_id=='unknown' folds into unaccounted_no_agent_id_tokens."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"

        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        tokens = {"input": 100, "output": 50, "cache_creation": 25, "cache_read": 0}
        telemetry_schema.record_agent_usage(
            state_path, session_id, telemetry_schema.UNKNOWN,
            tokens=tokens, token_confidence="low", status="counted", recorded_at="2026-08-26T12:00:30Z"
        )

        with open(state_path) as f:
            state = json.loads(f.read())

        if state.get("usage", {}).get("unaccounted_no_agent_id_tokens", 0) != 175:
            return False, f"unaccounted should be 175, got {state.get('usage', {}).get('unaccounted_no_agent_id_tokens')}"
        return True, ""


def test_read_usage_state_unavailable_on_missing_file():
    """read_usage_state returns available=False for missing file."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_path = Path(tmpdir) / "nonexistent.json"
        result = telemetry_schema.read_usage_state(state_path, "s123")
        if result["available"]:
            return False, "should be unavailable for missing file"
        return True, ""


def test_threshold_state_under_threshold():
    """threshold_state returns 'under-threshold' when counted <= threshold."""
    result = telemetry_schema.threshold_state(100, 200, None)
    if result != "under-threshold":
        return False, f"expected under-threshold, got {result}"
    return True, ""


def test_threshold_state_over_unreported():
    """threshold_state returns 'over-threshold-unreported' on first crossing."""
    result = telemetry_schema.threshold_state(300, 200, None)
    if result != "over-threshold-unreported":
        return False, f"expected over-threshold-unreported, got {result}"
    return True, ""


def test_threshold_state_over_reported():
    """threshold_state returns 'over-threshold-reported' when within same increment."""
    result = telemetry_schema.threshold_state(250, 200, 100)
    if result != "over-threshold-reported":
        return False, f"expected over-threshold-reported, got {result}"
    return True, ""


def test_threshold_state_escalation_on_new_increment():
    """threshold_state escalates to unreported when counting crosses next increment."""
    result = telemetry_schema.threshold_state(301, 200, 100)
    if result != "over-threshold-unreported":
        return False, f"expected over-threshold-unreported on new increment, got {result}"
    return True, ""


def test_mark_usage_crossing_reported_monotonic():
    """mark_usage_crossing_reported sets last_reported to current counted_tokens."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"

        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        tokens = {"input": 100, "output": 50, "cache_creation": 25, "cache_read": 0}
        telemetry_schema.record_agent_usage(
            state_path, session_id, "a1",
            tokens=tokens, token_confidence="low", status="counted", recorded_at="2026-08-26T12:00:30Z"
        )

        telemetry_schema.mark_usage_crossing_reported(state_path, session_id)

        with open(state_path) as f:
            state = json.loads(f.read())

        if state.get("usage", {}).get("last_reported_crossing_at_tokens") != 175:
            return False, f"last_reported should be 175 (current counted_tokens), got {state.get('usage', {}).get('last_reported_crossing_at_tokens')}"
        return True, ""


def test_record_seam_checked_appends():
    """record_seam_checked appends seam to seams_checked list."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"

        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        telemetry_schema.record_seam_checked(state_path, session_id, "round1-join")
        telemetry_schema.record_seam_checked(state_path, session_id, "gate-fix-loop")

        with open(state_path) as f:
            state = json.loads(f.read())

        seams = state.get("usage", {}).get("seams_checked", [])
        if seams != ["round1-join", "gate-fix-loop"]:
            return False, f"seams should be ['round1-join', 'gate-fix-loop'], got {seams}"
        return True, ""


def test_record_seam_checked_dedupes():
    """record_seam_checked deduplicates (no duplicate seams)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"

        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        telemetry_schema.record_seam_checked(state_path, session_id, "round1-join")
        telemetry_schema.record_seam_checked(state_path, session_id, "round1-join")

        with open(state_path) as f:
            state = json.loads(f.read())

        seams = state.get("usage", {}).get("seams_checked", [])
        if len(seams) != 1 or seams[0] != "round1-join":
            return False, f"should dedupe, got {seams}"
        return True, ""


def _spend(state_path, session_id, agent_id, counted_amount):
    tokens = {"input": counted_amount, "output": 0, "cache_creation": 0, "cache_read": 0}
    telemetry_schema.record_agent_usage(
        state_path, session_id, agent_id,
        tokens=tokens, token_confidence="low", status="counted", recorded_at="2026-08-26T12:00:30Z"
    )


def test_round1_join_mints_active_run_baseline():
    """record_seam_checked(seam='round1-join') mints active_run with the current total as baseline."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"
        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        _spend(state_path, session_id, "a1", 90000)
        telemetry_schema.record_seam_checked(state_path, session_id, "round1-join")

        with open(state_path) as f:
            state = json.loads(f.read())
        active_run = state.get("usage", {}).get("active_run", {})
        if active_run.get("baseline_counted_tokens") != 90000:
            return False, f"expected baseline 90000, got {active_run.get('baseline_counted_tokens')}"
        if not active_run.get("run_id"):
            return False, "active_run should have a run_id"
        return True, ""


def test_read_usage_state_counted_tokens_relative_to_baseline():
    """read_usage_state's counted_tokens excludes the active run's baseline (fix 6 / decision 13)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"
        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        _spend(state_path, session_id, "a1", 90000)
        telemetry_schema.record_seam_checked(state_path, session_id, "round1-join")

        result = telemetry_schema.read_usage_state(state_path, session_id)
        if result["counted_tokens"] != 0:
            return False, f"round1-join itself should show 0 (round-1 spend is the baseline), got {result['counted_tokens']}"

        _spend(state_path, session_id, "a2", 16000)
        result2 = telemetry_schema.read_usage_state(state_path, session_id)
        if result2["counted_tokens"] != 16000:
            return False, f"post-baseline spend should show 16000, got {result2['counted_tokens']}"
        return True, ""


def test_round1_join_reinvocation_resets_budget():
    """A second round1-join in the same session re-mints the baseline (fresh budget per run)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"
        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        _spend(state_path, session_id, "a1", 90000)
        telemetry_schema.record_seam_checked(state_path, session_id, "round1-join")
        telemetry_schema.record_seam_checked(state_path, session_id, "pre-fanout")

        telemetry_schema.mark_usage_crossing_reported(state_path, session_id)

        _spend(state_path, session_id, "a2", 5000)
        telemetry_schema.record_seam_checked(state_path, session_id, "round1-join")

        with open(state_path) as f:
            state = json.loads(f.read())
        usage = state.get("usage", {})
        if usage.get("last_reported_crossing_at_tokens") is not None:
            return False, f"re-invocation must reset last_reported_crossing_at_tokens, got {usage.get('last_reported_crossing_at_tokens')}"
        if usage.get("seams_checked") != ["round1-join"]:
            return False, f"re-invocation must reset seams_checked to just the new call, got {usage.get('seams_checked')}"
        if usage.get("active_run", {}).get("baseline_counted_tokens") != 95000:
            return False, f"new baseline should absorb all spend so far (95000), got {usage.get('active_run', {}).get('baseline_counted_tokens')}"
        return True, ""


def test_read_usage_state_folds_unaccounted_no_agent_id_tokens():
    """read_usage_state's counted_tokens includes unaccounted_no_agent_id_tokens (regression: was never read back)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"
        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        tokens = {"input": 1000, "output": 0, "cache_creation": 0, "cache_read": 0}
        telemetry_schema.record_agent_usage(
            state_path, session_id, telemetry_schema.UNKNOWN,
            tokens=tokens, token_confidence="low", status="counted", recorded_at="2026-08-26T12:00:30Z"
        )

        result = telemetry_schema.read_usage_state(state_path, session_id)
        if result["counted_tokens"] != 1000:
            return False, f"unaccounted_no_agent_id_tokens should fold into counted_tokens, got {result['counted_tokens']}"
        return True, ""


def test_mark_floor_reported_latches():
    """mark_floor_reported latches last_reported_floor_count monotonically."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"
        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        telemetry_schema.mark_floor_reported(state_path, session_id, 3)
        telemetry_schema.mark_floor_reported(state_path, session_id, 1)

        with open(state_path) as f:
            state = json.loads(f.read())
        if state.get("usage", {}).get("last_reported_floor_count") != 3:
            return False, f"should stay monotonic at 3, got {state.get('usage', {}).get('last_reported_floor_count')}"
        return True, ""


def test_read_usage_state_unavailable_when_only_seam_checked():
    """A seam check alone (no agent ever accounted) must not flip available to True."""
    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)
        session_id = "s123"
        state_path = telemetry_schema.session_meta_path(session_id, state_dir)
        telemetry_schema.init_session_state(state_path, session_id, "2026-08-26T12:00:00Z")

        telemetry_schema.record_seam_checked(state_path, session_id, "round1-join")

        result = telemetry_schema.read_usage_state(state_path, session_id)
        if result["available"]:
            return False, "a bare seam check with no accounted agent must not report available=True"
        return True, ""


def test_build_event_with_effort_mode_reviewer_count():
    """build_event includes effort, mode, and reviewer_count when provided."""
    event = telemetry_schema.build_event(
        "command.begin",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        effort="3",
        mode="local",
        reviewer_count=8,
    )
    return (
        event.get("effort") == "3"
        and event.get("mode") == "local"
        and event.get("reviewer_count") == 8
    ), f"got event: {event}"


def test_build_event_omits_optional_effort_mode_reviewer_count():
    """build_event omits effort, mode, reviewer_count when None."""
    event = telemetry_schema.build_event(
        "command.begin",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        effort=None,
        mode=None,
        reviewer_count=None,
    )
    return (
        "effort" not in event
        and "mode" not in event
        and "reviewer_count" not in event
    ), f"got event keys: {event.keys()}"


def test_validate_event_rejects_invalid_effort():
    """validate_event flags an effort value not in EFFORT_LEVELS."""
    event = telemetry_schema.build_event(
        "command.begin",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
    )
    event["effort"] = "6"  # Invalid effort level
    errors = telemetry_schema.validate_event(event)
    return any("effort" in e.lower() and "not in" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_event_rejects_invalid_mode():
    """validate_event flags a mode value not in RUN_MODES."""
    event = telemetry_schema.build_event(
        "command.begin",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
    )
    event["mode"] = "bogus"  # Invalid mode
    errors = telemetry_schema.validate_event(event)
    return any("mode" in e.lower() and "not in" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_event_rejects_negative_reviewer_count():
    """validate_event flags a negative reviewer_count."""
    event = telemetry_schema.build_event(
        "command.begin",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
    )
    event["reviewer_count"] = -1  # Negative count
    errors = telemetry_schema.validate_event(event)
    return any("reviewer_count" in e.lower() and "non-negative" in e.lower() for e in errors), f"got errors: {errors}"


def test_validate_event_accepts_valid_effort_mode_reviewer_count():
    """validate_event accepts a valid event with effort, mode, and reviewer_count."""
    event = telemetry_schema.build_event(
        "command.begin",
        session_id="123",
        timestamp="2026-08-26T12:00:00Z",
        effort="2",
        mode="pr",
        reviewer_count=5,
    )
    errors = telemetry_schema.validate_event(event)
    return len(errors) == 0, f"got errors: {errors}"


def test_evict_expired_drops_entries_older_than_12h():
    """_evict_expired drops an entry whose command_began_at is more than 12h old."""
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    old_began_at = (now - timedelta(hours=13)).isoformat()
    entries = {
        "old-id": {"session_id": "s1", "command": "old-cmd", "command_began_at": old_began_at},
    }
    telemetry_schema._evict_expired(entries, keep_id=None, now=now)
    return "old-id" not in entries, f"expected old-id evicted, got entries={entries}"


def test_evict_expired_keeps_entries_within_12h():
    """_evict_expired keeps an entry whose command_began_at is within 12h."""
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    recent_began_at = (now - timedelta(hours=1)).isoformat()
    entries = {
        "recent-id": {"session_id": "s1", "command": "recent-cmd", "command_began_at": recent_began_at},
    }
    telemetry_schema._evict_expired(entries, keep_id=None, now=now)
    return "recent-id" in entries, f"expected recent-id kept, got entries={entries}"


def test_evict_expired_never_evicts_keep_id():
    """_evict_expired never drops the keep_id entry, even if it's older than 12h."""
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    old_began_at = (now - timedelta(hours=48)).isoformat()
    entries = {
        "protected-id": {"session_id": "s1", "command": "cmd", "command_began_at": old_began_at},
    }
    telemetry_schema._evict_expired(entries, keep_id="protected-id", now=now)
    return "protected-id" in entries, f"expected protected-id kept (it's keep_id), got entries={entries}"


def test_evict_expired_enforces_hard_cap():
    """_evict_expired caps entries at COMMAND_STATE_MAX_ENTRIES, evicting oldest-begun first."""
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    max_entries = telemetry_schema.COMMAND_STATE_MAX_ENTRIES
    entries = {}
    for i in range(max_entries + 3):
        began_at = (now - timedelta(minutes=i)).isoformat()
        entries[f"id-{i}"] = {"session_id": "s1", "command": f"cmd-{i}", "command_began_at": began_at}
    telemetry_schema._evict_expired(entries, keep_id=None, now=now)
    if len(entries) != max_entries:
        return False, f"expected {max_entries} entries after cap, got {len(entries)}"
    # The 3 oldest (highest minute offset) should be the ones evicted.
    for i in range(max_entries, max_entries + 3):
        if f"id-{i}" in entries:
            return False, f"expected id-{i} (oldest) evicted under hard cap, but it survived"
    return True, ""


def test_evict_expired_hard_cap_never_evicts_keep_id():
    """_evict_expired's hard cap never evicts keep_id, even if it's the oldest entry."""
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    max_entries = telemetry_schema.COMMAND_STATE_MAX_ENTRIES
    entries = {}
    # keep_id is the oldest (largest minute offset) of the bunch.
    oldest_began_at = (now - timedelta(minutes=max_entries + 10)).isoformat()
    entries["keep-me"] = {"session_id": "s1", "command": "keep-cmd", "command_began_at": oldest_began_at}
    for i in range(max_entries + 2):
        began_at = (now - timedelta(minutes=i)).isoformat()
        entries[f"id-{i}"] = {"session_id": "s1", "command": f"cmd-{i}", "command_began_at": began_at}
    telemetry_schema._evict_expired(entries, keep_id="keep-me", now=now)
    return "keep-me" in entries, f"expected keep-me kept despite being oldest, got entries={entries}"


# Failure-class vocabulary for /implement-with-haiku (issue #259). Each doc class is a
# snake_case member; the kebab-case literal the doc used to emit must NOT be accepted.
IMPLEMENT_HAIKU_SNAKE_CLASSES = [
    "plan_not_found", "all_units_failed", "gate_not_converged", "resume_format_invalid",
    "resume_sha_not_found", "ancestry_invalid", "ancestry_invalid_after_drift",
    "working_tree_dirty", "detached_head", "outstanding_worktree", "resume_cancelled",
]
NEW_FAILURE_CLASSES = ["steps_skipped", "implementer_shortfall"] + IMPLEMENT_HAIKU_SNAKE_CLASSES


def test_new_failure_classes_accepted_by_outcome_failure():
    """outcome_failure accepts steps_skipped and every snake_case implement-with-haiku class."""
    rejected = []
    for cls in NEW_FAILURE_CLASSES:
        try:
            outcome = telemetry_schema.outcome_failure(cls)
        except ValueError:
            rejected.append(cls)
            continue
        if outcome != {"status": "failure", "class": cls}:
            rejected.append(f"{cls} -> {outcome}")
    return not rejected, f"rejected or malformed: {rejected}"


def test_new_failure_classes_are_schema_members():
    """Every new class is a FAILURE_CLASSES member."""
    missing = [c for c in NEW_FAILURE_CLASSES if c not in telemetry_schema.FAILURE_CLASSES]
    return not missing, f"not in FAILURE_CLASSES: {missing}"


def test_new_failure_classes_validate_in_command_end():
    """A command.end event carrying each new class passes validate_event."""
    problems = {}
    for cls in NEW_FAILURE_CLASSES:
        event = telemetry_schema.build_event(
            "command.end",
            session_id="123",
            timestamp="2026-10-09T12:00:00Z",
            outcome=telemetry_schema.outcome_failure(cls),
        )
        errors = telemetry_schema.validate_event(event)
        if errors:
            problems[cls] = errors
    return not problems, f"validation errors: {problems}"


def test_kebab_forms_of_implement_haiku_classes_rejected():
    """The retired kebab-case literals are rejected by outcome_failure and by validate_event."""
    accepted = []
    unflagged = []
    for snake in IMPLEMENT_HAIKU_SNAKE_CLASSES:
        kebab = snake.replace("_", "-")
        try:
            telemetry_schema.outcome_failure(kebab)
            accepted.append(kebab)
        except ValueError:
            pass
        event = telemetry_schema.build_event(
            "command.end",
            session_id="123",
            timestamp="2026-10-09T12:00:00Z",
            outcome={"status": "failure", "class": kebab},
        )
        if not any("class" in e.lower() for e in telemetry_schema.validate_event(event)):
            unflagged.append(kebab)
    ok = not accepted and not unflagged
    return ok, f"accepted by outcome_failure: {accepted}; not flagged by validate_event: {unflagged}"


def test_implementer_shortfall_kebab_rejected():
    """The kebab-case 'implementer-shortfall' is rejected by outcome_failure."""
    try:
        telemetry_schema.outcome_failure("implementer-shortfall")
        return False, "should have raised ValueError for kebab-case"
    except ValueError:
        return True, ""


def test_metrics_doc_names_every_failure_class():
    """docs/metrics.md mentions every FAILURE_CLASSES member (membership parity with the schema)."""
    metrics = (REPO_ROOT / "docs" / "metrics.md").read_text()
    missing = [
        cls for cls in sorted(telemetry_schema.FAILURE_CLASSES)
        if not re.search(r"(?<![A-Za-z0-9_])" + re.escape(cls) + r"(?![A-Za-z0-9_])", metrics)
    ]
    return not missing, f"FAILURE_CLASSES members absent from docs/metrics.md: {missing}"


if __name__ == "__main__":
    h = Harness("TELEMETRY_SCHEMA TEST SUITE")

    test_result = h.test_result

    # Event building tests
    print("[Section 1] Event building")
    passed, msg = test_invalid_event_type()
    test_result("invalid event_type rejected", passed, msg)

    passed, msg = test_missing_session_id()
    test_result("missing session_id rejected", passed, msg)

    passed, msg = test_missing_timestamp()
    test_result("missing timestamp rejected", passed, msg)

    passed, msg = test_tokens_filled_with_unknown()
    test_result("tokens dict filled with UNKNOWN", passed, msg)

    passed, msg = test_metric_fields_default_to_unknown()
    test_result("metric fields default to 'unknown'", passed, msg)

    passed, msg = test_optional_fields_omitted_when_none()
    test_result("optional fields omitted when None", passed, msg)

    print()

    # Outcome tests
    print("[Section 2] Outcome helpers")
    passed, msg = test_outcome_success()
    test_result("outcome_success", passed, msg)

    passed, msg = test_outcome_failure_valid()
    test_result("outcome_failure accepts valid class", passed, msg)

    passed, msg = test_outcome_failure_invalid()
    test_result("outcome_failure rejects invalid class", passed, msg)

    passed, msg = test_outcome_interrupted()
    test_result("outcome_interrupted", passed, msg)

    print()

    # Validation tests
    print("[Section 3] Event validation")
    passed, msg = test_validate_well_formed_event()
    test_result("well-formed event validates", passed, msg)

    passed, msg = test_validate_missing_schema_version()
    test_result("missing schema_version caught", passed, msg)

    passed, msg = test_validate_bad_event_type()
    test_result("bad event_type caught", passed, msg)

    passed, msg = test_validate_unparseable_timestamp()
    test_result("unparseable timestamp caught", passed, msg)

    passed, msg = test_validate_timestamp_with_trailing_z()
    test_result("timestamp with trailing Z accepted", passed, msg)

    passed, msg = test_validate_missing_session_id()
    test_result("missing session_id caught", passed, msg)

    passed, msg = test_validate_bad_outcome_status()
    test_result("bad outcome.status caught", passed, msg)

    passed, msg = test_validate_failure_missing_class()
    test_result("failure without class caught", passed, msg)

    passed, msg = test_validate_failure_bad_class()
    test_result("invalid failure.class caught", passed, msg)

    passed, msg = test_validate_findings_accepts_valid_keys()
    test_result("findings dict with valid keys accepted", passed, msg)

    passed, msg = test_validate_findings_rejects_unknown_key()
    test_result("findings dict rejects unknown key", passed, msg)

    passed, msg = test_validate_findings_rejects_negative_value()
    test_result("findings dict rejects negative value", passed, msg)

    passed, msg = test_validate_checks_accepts_valid_keys()
    test_result("checks dict with valid keys accepted", passed, msg)

    passed, msg = test_validate_checks_rejects_non_int_value()
    test_result("checks dict rejects non-int value", passed, msg)

    passed, msg = test_validate_findings_rejects_non_int_value()
    test_result("findings dict rejects non-int value", passed, msg)

    passed, msg = test_validate_checks_rejects_unknown_key()
    test_result("checks dict rejects unknown key", passed, msg)

    passed, msg = test_validate_checks_rejects_negative_value()
    test_result("checks dict rejects negative value", passed, msg)

    passed, msg = test_validate_findings_rejects_bool_value()
    test_result("findings dict rejects bool value", passed, msg)

    passed, msg = test_validate_checks_rejects_bool_value()
    test_result("checks dict rejects bool value", passed, msg)

    passed, msg = test_validate_findings_rejects_non_dict_value()
    test_result("findings dict rejects non-dict value", passed, msg)

    passed, msg = test_validate_checks_rejects_non_dict_value()
    test_result("checks dict rejects non-dict value", passed, msg)

    # New TypedDict and partial dict tests
    print("\n[Section 3.1] FindingsCounts and ChecksCounts TypedDict structure")
    passed, msg = test_findings_counts_typeddict_importable()
    test_result("FindingsCounts TypedDict importable and has correct annotations", passed, msg)

    passed, msg = test_checks_counts_typeddict_importable()
    test_result("ChecksCounts TypedDict importable and has correct annotations", passed, msg)

    passed, msg = test_findings_counts_typeddict_has_optional_keys()
    test_result("FindingsCounts all keys are optional (__total__=False)", passed, msg)

    passed, msg = test_checks_counts_typeddict_has_optional_keys()
    test_result("ChecksCounts all keys are optional (__total__=False)", passed, msg)

    print("\n[Section 3.2] Partial findings/checks dicts validation")
    passed, msg = test_validate_findings_accepts_subset_of_keys()
    test_result("findings dict with subset of keys accepted", passed, msg)

    passed, msg = test_validate_findings_accepts_single_key()
    test_result("findings dict with single key accepted", passed, msg)

    passed, msg = test_validate_findings_accepts_empty_dict()
    test_result("empty findings dict accepted", passed, msg)

    passed, msg = test_validate_checks_accepts_subset_of_keys()
    test_result("checks dict with subset of keys accepted", passed, msg)

    passed, msg = test_validate_checks_accepts_single_key()
    test_result("checks dict with single key accepted", passed, msg)

    passed, msg = test_validate_checks_accepts_empty_dict()
    test_result("empty checks dict accepted", passed, msg)

    print("\n[Section 3.3] Boundary cases and edge cases for findings/checks")
    passed, msg = test_validate_findings_accepts_zero_value()
    test_result("findings dict with zero value accepted", passed, msg)

    passed, msg = test_validate_checks_accepts_zero_value()
    test_result("checks dict with zero value accepted", passed, msg)

    passed, msg = test_validate_findings_rejects_mixed_valid_and_invalid_keys()
    test_result("findings dict rejects mixed valid/invalid keys", passed, msg)

    passed, msg = test_validate_checks_rejects_mixed_valid_and_invalid_keys()
    test_result("checks dict rejects mixed valid/invalid keys", passed, msg)

    passed, msg = test_validate_findings_all_valid_keys()
    test_result("findings all valid keys pass individually", passed, msg)

    passed, msg = test_validate_checks_all_valid_keys()
    test_result("checks all valid keys pass individually", passed, msg)

    print()

    # File append tests
    print("[Section 4] File operations")
    passed, msg = test_append_event_creates_file()
    test_result("append_event creates file and appends", passed, msg)

    passed, msg = test_append_event_appends_multiple()
    test_result("append_event appends to existing file", passed, msg)

    passed, msg = test_append_event_concurrent_writers()
    test_result("append_event survives real concurrent-process writers", passed, msg)

    passed, msg = test_default_log_path()
    test_result("default_log_path returns valid path", passed, msg)

    print()

    # Hardening tests: validation-before-write, file/dir permissions
    print("[Section 5] Hardening: validation and permissions")
    passed, msg = test_append_event_validates_before_write()
    test_result("append_event validates before write", passed, msg)

    passed, msg = test_append_event_creates_file_mode_0600()
    test_result("log file created at mode 0600", passed, msg)

    passed, msg = test_append_event_creates_parent_dir_mode_0700()
    test_result("parent dir created at mode 0700", passed, msg)

    passed, msg = test_append_event_preserves_existing_parent_permissions()
    test_result("existing parent permissions preserved", passed, msg)

    passed, msg = test_append_event_to_existing_common_dir()
    test_result("append to existing dir like /tmp works", passed, msg)

    print()

    # State file management tests
    print("[Section 6] State file operations")
    passed, msg = test_load_and_update_state_round_trip()
    test_result("load_and_update_state preserves across mutations", passed, msg)

    passed, msg = test_load_and_update_state_missing_file()
    test_result("load_and_update_state creates missing file", passed, msg)

    passed, msg = test_load_and_update_state_corrupt_file()
    test_result("load_and_update_state handles corrupt JSON gracefully", passed, msg)

    passed, msg = test_prune_stale_state_removes_old_files()
    test_result("prune_stale_state removes files older than cutoff", passed, msg)

    passed, msg = test_prune_stale_state_nonexistent_dir()
    test_result("prune_stale_state handles nonexistent directory", passed, msg)

    passed, msg = test_prune_boundary_just_past_cutoff()
    test_result("prune_stale_state: file at (now - max_age - 1) is pruned", passed, msg)

    passed, msg = test_prune_boundary_before_cutoff()
    test_result("prune_stale_state: file at (now - max_age + 60) survives", passed, msg)

    print()

    # State mismatch and ID validation tests
    print("[Section 7] State mismatch and ID validation")
    passed, msg = test_build_event_state_mismatch_field()
    test_result("build_event includes state_mismatch when provided", passed, msg)

    passed, msg = test_build_event_state_mismatch_omitted_when_none()
    test_result("build_event omits state_mismatch when None", passed, msg)

    passed, msg = test_validate_event_rejects_empty_command_id()
    test_result("validate_event rejects empty string command_id", passed, msg)

    passed, msg = test_validate_event_rejects_empty_stage_id()
    test_result("validate_event rejects empty string stage_id", passed, msg)

    passed, msg = test_validate_event_accepts_unknown_as_id()
    test_result("validate_event accepts 'unknown' as command_id/stage_id", passed, msg)

    print()

    # State directory and path functions
    print("[Section 8] State directory and path functions")
    passed, msg = test_default_state_dir()
    test_result("default_state_dir returns valid path", passed, msg)

    passed, msg = test_state_path_format()
    test_result("state_path returns correct format", passed, msg)

    passed, msg = test_state_path_isolation()
    test_result("state_path isolates different sessions", passed, msg)

    passed, msg = test_load_and_update_state_with_locking()
    test_result("load_and_update_state maintains atomicity under concurrent access", passed, msg)

    print()

    # Session/Agent state management tests
    print("[Section 9] Session/Agent state management")
    passed, msg = test_init_session_state_stores_session_id_and_began_at()
    test_result("init_session_state stores session_id and began_at", passed, msg)

    passed, msg = test_init_session_state_preserves_agents_on_repeat_call()
    test_result("init_session_state preserves agents on repeat call", passed, msg)

    passed, msg = test_init_session_state_on_uninitialized_file()
    test_result("init_session_state creates agents dict on new file", passed, msg)

    passed, msg = test_resolve_and_clear_session_began_at_returns_when_session_id_matches()
    test_result("resolve_and_clear_session_began_at returns when session_id matches", passed, msg)

    passed, msg = test_resolve_and_clear_session_began_at_returns_none_on_mismatch()
    test_result("resolve_and_clear_session_began_at returns None on mismatch", passed, msg)

    passed, msg = test_resolve_and_clear_session_began_at_deletes_file_on_match()
    test_result("resolve_and_clear_session_began_at deletes file on match", passed, msg)

    passed, msg = test_resolve_and_clear_session_began_at_leaves_file_untouched_on_mismatch()
    test_result("resolve_and_clear_session_began_at leaves file untouched on mismatch", passed, msg)

    passed, msg = test_resolve_and_clear_session_began_at_sweeps_agents_on_delete()
    test_result("resolve_and_clear_session_began_at sweeps agents on delete", passed, msg)

    passed, msg = test_record_agent_began_at_stores_with_session_id()
    test_result("record_agent_began_at stores agent with session_id", passed, msg)

    passed, msg = test_record_agent_began_at_overwrites_on_repeat()
    test_result("record_agent_began_at overwrites on repeat", passed, msg)

    passed, msg = test_resolve_and_clear_agent_began_at_returns_when_session_id_matches()
    test_result("resolve_and_clear_agent_began_at returns when session_id matches", passed, msg)

    passed, msg = test_resolve_and_clear_agent_began_at_returns_none_on_session_mismatch()
    test_result("resolve_and_clear_agent_began_at returns None on session mismatch", passed, msg)

    passed, msg = test_resolve_and_clear_agent_began_at_pops_even_on_mismatch()
    test_result("resolve_and_clear_agent_began_at pops even on session mismatch", passed, msg)

    passed, msg = test_resolve_and_clear_agent_began_at_handles_old_format_string()
    test_result("resolve_and_clear_agent_began_at handles old-format string entries", passed, msg)

    print()

    # Usage tracking and token accounting tests
    print("[Section 10] Transcript parsing and token accounting")
    passed, msg = test_parse_transcript_tokens_extracts_usage()
    test_result("parse_transcript_tokens extracts usage", passed, msg)

    passed, msg = test_parse_transcript_tokens_dedup_by_message_id()
    test_result("parse_transcript_tokens deduplicates by message.id", passed, msg)

    passed, msg = test_parse_transcript_tokens_unknown_on_missing_key()
    test_result("parse_transcript_tokens returns 'unknown' for missing keys", passed, msg)

    passed, msg = test_parse_transcript_tokens_unfinalized_id_detected()
    test_result("parse_transcript_tokens detects unfinalized ids", passed, msg)

    passed, msg = test_parse_transcript_tokens_finalized_id_not_counted()
    test_result("parse_transcript_tokens does not count finalized ids", passed, msg)

    passed, msg = test_parse_transcript_tokens_mixed_file()
    test_result("parse_transcript_tokens handles mixed finalized/unfinalized", passed, msg)

    passed, msg = test_parse_transcript_tokens_absent_stop_reason_not_counted()
    test_result("parse_transcript_tokens does not count missing stop_reason", passed, msg)

    passed, msg = test_parse_transcript_tokens_fields_always_present()
    test_result("parse_transcript_tokens always returns the three new fields", passed, msg)

    passed, msg = test_parse_transcript_tokens_malformed_content_no_raise()
    test_result("parse_transcript_tokens does not raise on malformed content", passed, msg)

    passed, msg = test_parse_transcript_tokens_bool_output_tokens_not_summed()
    test_result("parse_transcript_tokens ignores bool output_tokens on unfinalized ids", passed, msg)

    passed, msg = test_parse_transcript_tokens_return_contract_unchanged()
    test_result("parse_transcript_tokens preserves pre-existing return fields", passed, msg)

    passed, msg = test_parse_transcript_tokens_null_then_finalized_not_counted()
    test_result("parse_transcript_tokens: earlier null lines do not mark a finalized id unfinalized", passed, msg)

    passed, msg = test_parse_transcript_tokens_finalized_then_null_counted()
    test_result("parse_transcript_tokens: last-line null marks id unfinalized, chars sum all lines", passed, msg)

    passed, msg = test_parse_transcript_tokens_all_unparseable_raises()
    test_result("parse_transcript_tokens raises ValueError on all-unparseable input", passed, msg)

    passed, msg = test_content_chars_direct_contract()
    test_result("_content_chars direct never-raise contract", passed, msg)

    passed, msg = test_content_chars_codepoints_thinking_and_ascii_escapes()
    test_result("_content_chars: codepoints (text/thinking) and ASCII escapes (tool_use)", passed, msg)

    passed, msg = test_transcript_parse_result_declares_documented_keys()
    test_result("TranscriptParseResult declares the 9 documented keys", passed, msg)

    passed, msg = test_parse_transcript_tokens_last_cost_state_wins()
    test_result("parse_transcript_tokens: last cost_state wins", passed, msg)

    passed, msg = test_transcript_metrics_cli_emits_keys()
    test_result("CLI parse command emits the three unfinalized keys", passed, msg)

    passed, msg = test_counted_tokens_sums_three_keys()
    test_result("counted_tokens sums input+output+cache_creation", passed, msg)

    passed, msg = test_counted_tokens_returns_none_on_unknown()
    test_result("counted_tokens returns None on 'unknown'", passed, msg)

    passed, msg = test_counted_tokens_excludes_cache_read()
    test_result("counted_tokens excludes cache_read", passed, msg)

    print()

    # Agent usage recording tests
    print("[Section 11] Agent usage recording")
    passed, msg = test_record_agent_usage_folds_tokens()
    test_result("record_agent_usage folds counted tokens", passed, msg)

    passed, msg = test_record_agent_usage_idempotent_on_repeat()
    test_result("record_agent_usage idempotent on repeat agent_id", passed, msg)

    passed, msg = test_record_agent_usage_session_mismatch_guard()
    test_result("record_agent_usage guards on session_id mismatch", passed, msg)

    passed, msg = test_record_agent_usage_unknown_agent_id()
    test_result("record_agent_usage handles agent_id='unknown'", passed, msg)

    print()

    # Usage state reading tests
    print("[Section 12] Usage state reading")
    passed, msg = test_read_usage_state_unavailable_on_missing_file()
    test_result("read_usage_state unavailable for missing file", passed, msg)

    print()

    # Threshold and crossing tests
    print("[Section 13] Threshold calculation and seam tracking")
    passed, msg = test_threshold_state_under_threshold()
    test_result("threshold_state: under-threshold", passed, msg)

    passed, msg = test_threshold_state_over_unreported()
    test_result("threshold_state: over-threshold-unreported on first crossing", passed, msg)

    passed, msg = test_threshold_state_over_reported()
    test_result("threshold_state: over-threshold-reported within increment", passed, msg)

    passed, msg = test_threshold_state_escalation_on_new_increment()
    test_result("threshold_state: escalate on new increment", passed, msg)

    passed, msg = test_mark_usage_crossing_reported_monotonic()
    test_result("mark_usage_crossing_reported monotonic", passed, msg)

    passed, msg = test_record_seam_checked_appends()
    test_result("record_seam_checked appends seam", passed, msg)

    passed, msg = test_record_seam_checked_dedupes()
    test_result("record_seam_checked deduplicates", passed, msg)

    print()

    # Run-scoped budget tests (fix 6 / decision 13)
    print("[Section 14] Run-scoped budget (active_run baseline)")
    passed, msg = test_round1_join_mints_active_run_baseline()
    test_result("round1-join mints active_run baseline", passed, msg)

    passed, msg = test_read_usage_state_counted_tokens_relative_to_baseline()
    test_result("read_usage_state counted_tokens relative to baseline", passed, msg)

    passed, msg = test_round1_join_reinvocation_resets_budget()
    test_result("round1-join re-invocation resets budget", passed, msg)

    passed, msg = test_read_usage_state_folds_unaccounted_no_agent_id_tokens()
    test_result("read_usage_state folds unaccounted_no_agent_id_tokens", passed, msg)

    passed, msg = test_mark_floor_reported_latches()
    test_result("mark_floor_reported latches monotonically", passed, msg)

    passed, msg = test_read_usage_state_unavailable_when_only_seam_checked()
    test_result("read_usage_state unavailable when only seam checked", passed, msg)

    print()

    # Effort/mode/reviewer_count field tests
    print("[Section 15] Effort, mode, and reviewer_count fields")
    passed, msg = test_build_event_with_effort_mode_reviewer_count()
    test_result("build_event includes effort, mode, reviewer_count when provided", passed, msg)

    passed, msg = test_build_event_omits_optional_effort_mode_reviewer_count()
    test_result("build_event omits effort, mode, reviewer_count when None", passed, msg)

    passed, msg = test_validate_event_rejects_invalid_effort()
    test_result("validate_event rejects invalid effort value", passed, msg)

    passed, msg = test_validate_event_rejects_invalid_mode()
    test_result("validate_event rejects invalid mode value", passed, msg)

    passed, msg = test_validate_event_rejects_negative_reviewer_count()
    test_result("validate_event rejects negative reviewer_count", passed, msg)

    passed, msg = test_validate_event_accepts_valid_effort_mode_reviewer_count()
    test_result("validate_event accepts valid effort, mode, reviewer_count", passed, msg)

    print()

    # Per-entry eviction tests
    print("[Section 16] Per-entry eviction (_evict_expired)")
    passed, msg = test_evict_expired_drops_entries_older_than_12h()
    test_result("_evict_expired drops entries older than 12h", passed, msg)

    passed, msg = test_evict_expired_keeps_entries_within_12h()
    test_result("_evict_expired keeps entries within 12h", passed, msg)

    passed, msg = test_evict_expired_never_evicts_keep_id()
    test_result("_evict_expired never evicts keep_id", passed, msg)

    passed, msg = test_evict_expired_enforces_hard_cap()
    test_result("_evict_expired enforces hard cap, oldest-first", passed, msg)

    passed, msg = test_evict_expired_hard_cap_never_evicts_keep_id()
    test_result("_evict_expired hard cap never evicts keep_id", passed, msg)

    print()

    # Failure-class vocabulary for /implement-with-haiku (issue #259)
    print("[Section 17] implement-with-haiku failure classes, implementer_shortfall, and steps_skipped")
    passed, msg = test_new_failure_classes_accepted_by_outcome_failure()
    test_result("outcome_failure accepts steps_skipped, implementer_shortfall and the 11 snake_case doc classes", passed, msg)

    passed, msg = test_new_failure_classes_are_schema_members()
    test_result("new failure classes are FAILURE_CLASSES members", passed, msg)

    passed, msg = test_new_failure_classes_validate_in_command_end()
    test_result("command.end with each new failure class validates", passed, msg)

    passed, msg = test_kebab_forms_of_implement_haiku_classes_rejected()
    test_result("kebab-case forms of the doc classes are rejected", passed, msg)

    passed, msg = test_implementer_shortfall_kebab_rejected()
    test_result("kebab-case 'implementer-shortfall' is rejected", passed, msg)

    passed, msg = test_metrics_doc_names_every_failure_class()
    test_result("docs/metrics.md names every FAILURE_CLASSES member", passed, msg)

    print()

    h.summarize_and_exit()
