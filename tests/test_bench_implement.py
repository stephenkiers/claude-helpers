#!/usr/bin/env python3
"""
Test suite for the benchmark runner (scripts/bench-implement.py).

Covers: fixture verification, record validity, selection logic (the select
subcommand run as a real process), report totals, and the run pipeline
(telemetry parsing, command construction, and run_batch end to end with a fake
claude runner). No test calls the real claude CLI.

Run with: python3 tests/test_bench_implement.py
"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import REPO_ROOT, Harness

SCRIPT = REPO_ROOT / "scripts" / "bench-implement.py"
FIXTURE_DIR = REPO_ROOT / "benchmarks" / "implement-with-haiku"
VALID_SHA = "7608b63a0cea58257323e64bc12aab2fd7104ab4"


def run_bench_script(args, cwd=None):
    """Run the bench-implement.py script and return (returncode, stdout, stderr)."""
    cmd = [sys.executable, str(SCRIPT)] + args
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        cwd=cwd,
    )
    return result.returncode, result.stdout, result.stderr


def _load_bench_module():
    """Load scripts/bench-implement.py as a module (hyphenated name, so importlib is needed)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("bench_implement", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The stages the shipped proposals.json targets (metric keys excluded).
TARGETED_STAGES = ["fanout", "final-check", "plan-sizing", "round1-join", "round3-followup", "round4-closure"]

PROPOSAL_STAGES = [
    "fanout", "round2-apply", "round4-closure", "judge-sonnet", "judge-opus",
    "plan-sizing", "round1-join", "final-check", "round3-followup",
    "ledger_calls_seconds", "serial_test_loop_seconds", "judge_opus_count",
]


def _bench_record(stages, wall_seconds=1000.0):
    """A complete, valid-looking run record with the given stages and total wall time."""
    return {
        "valid": True,
        "invalid_reasons": [],
        "tooling_sha": "abc123def456",
        "base_sha": VALID_SHA,
        "fixture_version": 1,
        "expected_units": 3,
        "units": 3,
        "outcome": "success",
        "wall_seconds": wall_seconds,
        "job_count": 4,
        "load": {"before": 0.5, "after": 1.0},
        "machine": {"cpu_count": 8},
        "stages": dict(stages),
    }


def _all_stages(value=10.0):
    return {name: value for name in PROPOSAL_STAGES}


def _write_runs(before_dir, records, prefix="before"):
    before_dir.mkdir(parents=True, exist_ok=True)
    for i, rec in enumerate(records):
        (before_dir / f"{prefix}-{i}.json").write_text(json.dumps(rec))


def _reasons(result):
    return result[1]


# ---------------------------------------------------------------------------
# Fixture verification
# ---------------------------------------------------------------------------

def test_fixture_plan_sha256_mismatch():
    """verify_fixture on a copy of the fixture with a tampered plan.md raises a plan_sha256 mismatch."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as tmpdir:
        fixture_copy = Path(tmpdir) / "fixture"
        shutil.copytree(str(FIXTURE_DIR), str(fixture_copy))
        # Sanity: the untampered copy passes the sha check (it may fail later on base_sha, never on sha256).
        try:
            mod.verify_fixture(fixture_copy, REPO_ROOT)
        except ValueError as e:
            if "plan_sha256 mismatch" in str(e):
                return False, f"untampered fixture copy already mismatches: {e}"
        with open(fixture_copy / "plan.md", "a") as f:
            f.write("\ntampered\n")
        try:
            mod.verify_fixture(fixture_copy, REPO_ROOT)
        except ValueError as e:
            if "plan_sha256 mismatch" in str(e):
                return True, ""
            return False, f"expected a plan_sha256 mismatch, got: {e}"
        return False, "verify_fixture accepted a tampered plan.md"


def test_fixture_exists():
    """The fixture directory and required files exist."""
    if not FIXTURE_DIR.exists():
        return False, f"Fixture directory not found: {FIXTURE_DIR}"

    required_files = ["fixture.json", "plan.md", "README.md"]
    missing = [fname for fname in required_files if not (FIXTURE_DIR / fname).exists()]
    if missing:
        return False, f"Missing fixture files: {missing}"
    return True, ""


def test_fixture_structure_valid():
    """fixture.json has required keys."""
    fixture_file = FIXTURE_DIR / "fixture.json"
    if not fixture_file.exists():
        return False, "fixture.json not found"

    try:
        fixture = json.loads(fixture_file.read_text())
    except json.JSONDecodeError as e:
        return False, f"fixture.json invalid JSON: {e}"

    required_keys = {"fixture_version", "base_sha", "plan_sha256", "expected_units", "target_config"}
    missing = required_keys - set(fixture.keys())
    if missing:
        return False, f"fixture.json missing keys: {missing}"
    return True, ""


def test_targeted_stages_match_shipped_proposals():
    """TARGETED_STAGES in this suite matches what the shipped proposals.json targets."""
    mod = _load_bench_module()
    got = mod.stage_names_from_proposals(mod.load_proposals(FIXTURE_DIR / "proposals.json"))
    if got != sorted(TARGETED_STAGES):
        return False, f"shipped proposals target {got}, suite expects {sorted(TARGETED_STAGES)}"
    return True, ""


# ---------------------------------------------------------------------------
# Selection logic (custom proposals, the select subcommand as a real process)
# ---------------------------------------------------------------------------

def _select_p1_status(stage_seconds, wall_seconds, min_seconds, status="candidate", extra=None):
    """Run select on two runs with stage1 = stage_seconds and the given total; return (P1 entry, error)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        before_dir = tmp / "before"
        proposals = {
            "defaults": {"min_share_pct": 5, "min_seconds": min_seconds},
            "proposals": [
                dict({"id": "P1", "status": status, "stages": ["stage1"], "min_share_pct": 5,
                      "min_seconds": min_seconds}, **(extra or {}))
            ],
        }
        proposals_file = tmp / "proposals.json"
        proposals_file.write_text(json.dumps(proposals))
        rec = _bench_record({"stage1": stage_seconds}, wall_seconds=wall_seconds)
        _write_runs(before_dir, [rec, rec])
        code, stdout, stderr = run_bench_script(
            ["select", "--before", str(before_dir), "--proposals", str(proposals_file)], cwd=str(tmp)
        )
        if code != 0:
            return None, f"select failed: {stderr}"
        selection_file = before_dir / "selection.json"
        if not selection_file.exists():
            return None, "selection.json not written"
        selection = json.loads(selection_file.read_text())
        for prop in selection.get("proposals", []):
            if prop.get("id") == "P1":
                return prop, ""
        return None, "P1 missing from selection"


def test_selection_dropped_never_qualifies():
    """A dropped proposal is reported as not qualifying, with its reference, even when its stage would clear the bar."""
    prop, msg = _select_p1_status(stage_seconds=3000.0, wall_seconds=6000.0, min_seconds=180,
                                  status="dropped", extra={"dropped_ref": "docs/experiments/x.md"})
    if prop is None:
        return False, msg
    if prop.get("status") != "does-not-qualify" or "docs/experiments/x.md" not in prop.get("reason", ""):
        return False, f"unexpected entry: {prop}"
    return True, ""


def test_selection_candidate_qualifies_at_5_percent():
    """With mean total wall time 6000s, a candidate at 300s (5%) qualifies on the share rule alone."""
    # min_seconds 400 is above 300, so only the 5% share bar (300s) can pass.
    prop, msg = _select_p1_status(stage_seconds=300.0, wall_seconds=6000.0, min_seconds=400)
    if prop is None:
        return False, msg
    if prop.get("status") != "qualifies":
        return False, f"P1 at 5% of 6000s should qualify, got {prop}"
    numbers = prop.get("numbers", {})
    if numbers.get("mean_total_wall") != 6000.0 or numbers.get("threshold") != 300.0:
        return False, f"expected mean_total_wall 6000 and threshold 300 (share bar), got {numbers}"
    return True, ""


def test_selection_candidate_qualifies_at_min_seconds():
    """A candidate at 180s (exactly min_seconds) qualifies even though 5% of the total is larger."""
    prop, msg = _select_p1_status(stage_seconds=180.0, wall_seconds=10000.0, min_seconds=180)
    if prop is None:
        return False, msg
    if prop.get("status") != "qualifies":
        return False, f"P1 at exactly min_seconds should qualify, got {prop}"
    if prop.get("numbers", {}).get("threshold") != 180:
        return False, f"threshold should be the seconds bar 180, got {prop.get('numbers')}"
    return True, ""


def test_selection_candidate_does_not_qualify_below_threshold():
    """With 6000s total, a candidate at 170s (2.8%) is below both bars and does-not-qualify."""
    prop, msg = _select_p1_status(stage_seconds=170.0, wall_seconds=6000.0, min_seconds=180)
    if prop is None:
        return False, msg
    if prop.get("status") != "does-not-qualify":
        return False, f"P1 below threshold should not qualify, got {prop}"
    return True, ""


def test_select_default_proposals_resolve_from_fixture_dir_not_cwd():
    """select with no proposals file argument finds the shipped fixture proposals from an unrelated cwd."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        before_dir = tmp / "before"
        _write_runs(before_dir, [_bench_record(_all_stages()), _bench_record(_all_stages())])
        code, stdout, stderr = run_bench_script(["select", "--before", str(before_dir)], cwd=str(tmp))
        if code != 0:
            return False, f"select exited {code} from unrelated cwd: {stderr}"
        selection_file = before_dir / "selection.json"
        if not selection_file.exists():
            return False, "selection.json not written"
        selection = json.loads(selection_file.read_text())
        ids = {p.get("id") for p in selection.get("proposals", [])}
        expected = {"P1", "P2", "P3", "P4", "P5", "P6", "P7"}
        if not expected.issubset(ids):
            return False, f"shipped proposals P1-P7 not all present, got ids {sorted(i for i in ids if i)}"
        return True, ""


def test_select_malformed_run_file_is_skipped_without_traceback():
    """A malformed JSON run file is skipped; select still succeeds on two valid runs and prints no traceback."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        before_dir = tmp / "before"
        _write_runs(before_dir, [_bench_record(_all_stages()), _bench_record(_all_stages())])
        (before_dir / "before-broken.json").write_text("{not json")
        code, stdout, stderr = run_bench_script(["select", "--before", str(before_dir)], cwd=str(tmp))
        if "Traceback" in stderr or "Traceback" in stdout:
            return False, f"select printed a traceback for a malformed run file: {stderr}"
        if code != 0:
            return False, f"select should skip the malformed file and succeed, exited {code}: {stderr}"
        runs = json.loads((before_dir / "selection.json").read_text()).get("runs", {})
        if runs.get("valid") != 2 or runs.get("invalid") != 1:
            return False, f"selection should count 2 valid and 1 invalid run, got {runs}"
        return True, ""


def test_select_one_valid_run_error_reports_valid_count():
    """With one valid run and one malformed run, select exits non-zero, no traceback, and states the valid count (1)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        before_dir = tmp / "before"
        _write_runs(before_dir, [_bench_record(_all_stages())])
        (before_dir / "before-broken.json").write_text("{not json")
        code, stdout, stderr = run_bench_script(["select", "--before", str(before_dir)], cwd=str(tmp))
        if "Traceback" in stderr:
            return False, f"select printed a traceback: {stderr}"
        if code == 0:
            return False, "select with fewer than two valid runs should exit non-zero"
        if "found 1 valid" not in stderr:
            return False, f"error should include the valid-run count 1, got: {stderr!r}"
        return True, ""


def test_select_revalidates_records_marked_valid():
    """A record that says valid: true but lacks wall_seconds is skipped by select, not trusted."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as tmpdir:
        before_dir = Path(tmpdir) / "before"
        bad = _bench_record(_all_stages())
        del bad["wall_seconds"]
        _write_runs(before_dir, [_bench_record(_all_stages()), bad])
        try:
            mod.select(before_dir, FIXTURE_DIR / "proposals.json")
        except ValueError as e:
            if "found 1 valid" in str(e) and "before-1.json" in str(e):
                return True, ""
            return False, f"unexpected error: {e}"
        return False, "select used a record with no wall_seconds"


def _share_rule_status(fanout_seconds, wall_seconds):
    """Run select with P7's metric (sweep_share_seconds) at the given value and total; return P7's status."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)
        before_dir = tmp / "before"
        stages = _all_stages(0.0)
        stages["fanout"] = fanout_seconds
        rec = _bench_record(stages, wall_seconds=wall_seconds)
        rec["metrics"] = {"sweep_share_seconds": fanout_seconds}
        _write_runs(before_dir, [rec, rec])
        code, stdout, stderr = run_bench_script(["select", "--before", str(before_dir)], cwd=str(tmp))
        if code != 0:
            return None, f"select failed: {stderr}"
        selection = json.loads((before_dir / "selection.json").read_text())
        for prop in selection.get("proposals", []):
            if prop.get("id") == "P7":
                return prop.get("status"), ""
        return None, "P7 missing from selection"


def test_share_rule_at_exactly_five_percent_qualifies():
    """fanout = 5 of a wall total of 100 (5%), well under min_seconds 180: the share rule alone qualifies P7."""
    status, msg = _share_rule_status(fanout_seconds=5.0, wall_seconds=100.0)
    if status is None:
        return False, msg
    if status != "qualifies":
        return False, f"P7 at exactly 5% share should qualify, got status {status!r}"
    return True, ""


def test_share_rule_just_below_five_percent_does_not_qualify():
    """fanout = 149 of a wall total of 3000 (just under the 150s share bar, itself below min_seconds 180): P7 must not qualify."""
    status, msg = _share_rule_status(fanout_seconds=149.0, wall_seconds=3000.0)
    if status is None:
        return False, msg
    if status != "does-not-qualify":
        return False, f"P7 just under 5% share should not qualify, got status {status!r}"
    return True, ""


# ---------------------------------------------------------------------------
# Record validity
# ---------------------------------------------------------------------------

def test_validate_record_accepts_full_record_and_rejects_empty_stages():
    """A complete record is valid; the same record with empty stages is invalid for missing stage telemetry."""
    mod = _load_bench_module()
    good = mod.validate_record(_bench_record(_all_stages()))
    if not good[0]:
        return False, f"a complete record with all proposal stages should be valid, got {_reasons(good)}"
    empty = mod.validate_record(_bench_record({}))
    if empty[0]:
        return False, "a record with empty stages must not be valid"
    expected = {"no stage telemetry recorded"} | {f"missing stage: {s}" for s in TARGETED_STAGES}
    if set(_reasons(empty)) != expected:
        return False, f"empty stages should fail only for missing stages, got {_reasons(empty)}"
    return True, ""


def test_validate_record_rejects_bool_where_int_required():
    """A bool in an int field (units) is rejected even though bool is an int subclass."""
    mod = _load_bench_module()
    rec = _bench_record(_all_stages())
    rec["expected_units"] = 1  # True == 1, so only the type check can reject units=True
    rec["units"] = True
    result = mod.validate_record(rec)
    if result[0]:
        return False, "units=True (a bool) must be rejected where an int is required"
    if _reasons(result) != ["units has wrong type: bool, expected int"]:
        return False, f"expected only the units type reason, got {_reasons(result)}"
    return True, ""


def test_validate_record_requires_proposal_targeted_stages():
    """A record missing any stage the shipped proposals target is invalid for exactly that missing stage."""
    mod = _load_bench_module()
    for missing in TARGETED_STAGES:
        stages = _all_stages()
        del stages[missing]
        result = mod.validate_record(_bench_record(stages))
        if result[0]:
            return False, f"record missing proposal stage {missing!r} must be invalid"
        if _reasons(result) != [f"missing stage: {missing}"]:
            return False, f"record missing {missing!r} should fail only for it, got {_reasons(result)}"
    return True, ""


def test_validate_record_requires_positive_wall_seconds():
    """wall_seconds must be present and a positive number."""
    mod = _load_bench_module()
    for value in (None, 0, -1.0, "12", True):
        rec = _bench_record(_all_stages())
        rec["wall_seconds"] = value
        result = mod.validate_record(rec)
        if result[0] or not any(r.startswith("wall_seconds must be a positive number") for r in _reasons(result)):
            return False, f"wall_seconds={value!r} should be rejected, got {result}"
    rec = _bench_record(_all_stages())
    del rec["wall_seconds"]
    if _reasons(mod.validate_record(rec)) != ["missing key: wall_seconds"]:
        return False, "a record without wall_seconds should fail for the missing key"
    return True, ""


def test_validate_record_flags_unknown_units_and_bad_outcome():
    """units None (no unit count reported) and a non-success outcome each make a record invalid."""
    mod = _load_bench_module()
    rec = _bench_record(_all_stages())
    rec["units"] = None
    if "unit count unknown" not in _reasons(mod.validate_record(rec)):
        return False, "units None should be flagged as an unknown unit count"
    rec = _bench_record(_all_stages())
    rec["outcome"] = "claude exit 1"
    if _reasons(mod.validate_record(rec)) != ["outcome: claude exit 1"]:
        return False, "a non-success outcome should be the only reason"
    return True, ""


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def test_report_total_uses_wall_seconds_and_skips_invalid():
    """report's total is the mean wall_seconds, not the stage sum, and invalid runs are skipped and counted."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        before_dir, after_dir = tmp / "before", tmp / "after"
        stages = {"s1": 50.0}
        _write_runs(before_dir, [_bench_record(stages, 1000.0), _bench_record(stages, 1100.0)])
        invalid = _bench_record(stages, 1.0)
        invalid["outcome"] = "claude exit 1"
        _write_runs(after_dir, [_bench_record(stages, 600.0), _bench_record(stages, 700.0), invalid], prefix="after")
        data = mod.report(before_dir, after_dir, required_stages=["s1"])
    total = data.get("total") or {}
    if total.get("before_mean") != 1050.0 or total.get("after_mean") != 650.0:
        return False, f"total should average wall_seconds (1050 -> 650), got {total}"
    if total.get("verdict") != "real":
        return False, f"a 400s drop against 100s ranges should be real, got {total}"
    if data["runs"]["after"] != {"valid": 2, "invalid": 1}:
        return False, f"after runs should count 2 valid, 1 invalid, got {data['runs']}"
    return True, ""


# ---------------------------------------------------------------------------
# Run pipeline pieces
# ---------------------------------------------------------------------------

def test_build_claude_command_exact_flags():
    """The claude command is an argument list with the exact headless flags."""
    mod = _load_bench_module()
    cmd = mod.build_claude_command(Path("/tmp/x/plan.md"))
    expected = [
        "claude", "-p", "/implement-with-haiku /tmp/x/plan.md",
        "--output-format", "json", "--permission-mode", "bypassPermissions", "--model", "sonnet",
        "--append-system-prompt", mod.BENCH_STEER,
    ]
    if cmd != expected:
        return False, f"got {cmd}"
    return True, ""


def test_read_new_events_reads_only_after_offset():
    """Only lines appended after the recorded offset are returned; junk lines are skipped."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as tmpdir:
        log = Path(tmpdir) / "events.jsonl"
        if mod.telemetry_offset(log) != 0:
            return False, "a missing log should have offset 0"
        log.write_text(json.dumps({"n": 1}) + "\n")
        offset = mod.telemetry_offset(log)
        with open(log, "a") as f:
            f.write(json.dumps({"n": 2}) + "\nnot json\n[1]\n" + json.dumps({"n": 3}) + "\n")
        events = mod.read_new_events(log, offset)
    if [e.get("n") for e in events] != [2, 3]:
        return False, f"expected events 2 and 3, got {events}"
    return True, ""


def _ev(event_type, command_id, **fields):
    event = {"event_type": event_type, "command_id": command_id, "session_id": "s1"}
    event.update(fields)
    return event


def test_summarize_picks_command_by_cwd_and_sums_stages():
    """The run's command is the implement-with-haiku command.begin in the worktree; its stage.end times are summed."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as tmpdir:
        wt = Path(tmpdir) / "wt"
        (wt / "sub").mkdir(parents=True)
        other = Path(tmpdir) / "other"
        other.mkdir()
        events = [
            _ev("command.begin", "c-other", command="implement-with-haiku", cwd=str(other)),
            _ev("command.begin", "c-review", command="expert-review", cwd=str(wt)),
            _ev("command.begin", "c-run", command="implement-with-haiku", cwd=str(wt / "sub")),
            _ev("stage.end", "c-run", stage="fanout", elapsed_seconds=10, outcome={"status": "success"}),
            _ev("stage.end", "c-run", stage="fanout", elapsed_seconds=2.5, outcome={"status": "success"}),
            _ev("stage.end", "c-run", stage="final-check", elapsed_seconds="unknown", outcome={"status": "success"}),
            _ev("stage.end", "c-other", stage="fanout", elapsed_seconds=999, outcome={"status": "success"}),
            _ev("stage.end", "c-review", stage="fanout", elapsed_seconds=999, outcome={"status": "success"}),
            _ev("command.end", "c-run", command="implement-with-haiku", outcome={"status": "success"}),
        ]
        summary = mod.summarize_run_telemetry(events, wt)
    if summary["command_id"] != "c-run":
        return False, f"picked command {summary['command_id']!r}, expected c-run"
    if summary["stages"] != {"fanout": 12.5}:
        return False, f"stages should be {{'fanout': 12.5}}, got {summary['stages']}"
    if summary["command_status"] != "success" or summary["invalid_reasons"]:
        return False, f"unexpected status/reasons: {summary}"
    return True, ""


def test_summarize_swept_or_interrupted_stage_is_invalid():
    """A stage.end that is swept, or has outcome interrupted, makes the run invalid."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as tmpdir:
        wt = Path(tmpdir)
        cases = [
            _ev("stage.end", "c1", stage="fanout", elapsed_seconds=1, outcome={"status": "interrupted"}),
            _ev("stage.end", "c1", stage="fanout", elapsed_seconds=1, outcome={"status": "success"}, swept=True),
        ]
        for bad in cases:
            events = [_ev("command.begin", "c1", command="implement-with-haiku", cwd=str(wt)), bad]
            summary = mod.summarize_run_telemetry(events, wt)
            if summary["invalid_reasons"] != ["swept/interrupted stage"]:
                return False, f"{bad} should mark the run invalid, got {summary['invalid_reasons']}"
        summary = mod.summarize_run_telemetry([], wt)
        if not summary["invalid_reasons"] or summary["command_id"] is not None:
            return False, "no matching command.begin should be invalid"
    return True, ""


def test_outcome_and_units_parsing():
    """claude JSON output, UNITS lines and outcome combination parse as documented."""
    mod = _load_bench_module()
    info = mod.parse_claude_output(json.dumps({"is_error": False, "result": "ok\nUNITS: 3\n", "session_id": "s"}))
    if info != {"is_error": False, "result": "ok\nUNITS: 3\n", "session_id": "s"}:
        return False, f"parse_claude_output got {info}"
    if mod.parse_claude_output("garbage") != {"is_error": None, "result": None, "session_id": None}:
        return False, "unparseable output should give all None"
    if mod.units_from_result("UNITS: 2\nlater\nUNITS: 3") != 3 or mod.units_from_result("no units") is not None:
        return False, "units_from_result should take the last UNITS line, else None"
    timing = "TIMING\n  Round 1 (implement):        06:12  [3 units in parallel]\n"
    if mod.units_from_result(timing) != 3:
        return False, "units_from_result should fall back to the Round 1 TIMING line"
    summary = "ROUND 1 — Implementer\n  Units: 3   Applied clean: 3   Conflicts: 0\n"
    if mod.units_from_result(summary) != 3:
        return False, "units_from_result should fall back to the summary's Units: line"
    checks = [
        ((0, False, "success"), "success"),
        ((1, False, "success"), "claude exit 1"),
        ((0, True, "success"), "claude reported is_error"),
        ((0, False, None), "no command.end"),
        ((0, False, "failure"), "command.end failure"),
    ]
    for args, want in checks:
        if mod.determine_outcome(*args) != want:
            return False, f"determine_outcome{args} = {mod.determine_outcome(*args)!r}, want {want!r}"
    return True, ""


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false"] + list(args),
        check=True, capture_output=True, text=True,
    )


def _make_bench_repo(tmp):
    """A temp git repo with a base commit and a committed fixture dir; returns (repo, fixture_dir, base_sha)."""
    import hashlib
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "README").write_text("base\n")
    _git(repo, "add", "README")
    _git(repo, "commit", "-q", "-m", "base")
    base_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    fixture_dir = repo / "fixture"
    fixture_dir.mkdir()
    plan = "# plan\n\nStep 1: do a thing.\n"
    (fixture_dir / "plan.md").write_text(plan)
    (fixture_dir / "fixture.json").write_text(json.dumps({
        "fixture_version": 1,
        "base_sha": base_sha,
        "plan_sha256": hashlib.sha256(plan.encode()).hexdigest(),
        "expected_units": 3,
        "target_config": {"repo_cache": {"commands": {"check": "just check"}}, "project_yaml": "commands: {}\n"},
    }))
    (fixture_dir / "proposals.json").write_text(json.dumps({
        "fixture_version": 1,
        "proposals": [{"id": "P1", "status": "candidate", "stages": ["fanout"]}],
    }))
    _git(repo, "add", "fixture")
    _git(repo, "commit", "-q", "-m", "fixture")
    return repo, fixture_dir, base_sha


class FakeClaude:
    """Stands in for subprocess.run of the claude CLI: checks the worktree and appends telemetry."""

    def __init__(self, log, stage_events=None):
        self.log = log
        self.calls = []
        self.stage_events = stage_events or [
            {"stage": "fanout", "elapsed_seconds": 12.5, "outcome": {"status": "success"}},
        ]
        self.problems = []

    def __call__(self, cmd, cwd=None, **kwargs):
        if list(cmd) == ["claude", "--version"]:
            self.version_calls = getattr(self, "version_calls", 0) + 1
            return subprocess.CompletedProcess(cmd, 0, stdout="2.0.0 (Claude Code)\n", stderr="")
        n = len(self.calls) + 1
        self.calls.append({"cmd": list(cmd), "cwd": cwd, "kwargs": kwargs})
        wt = Path(cwd)
        cache = json.loads((wt / ".claude" / "repo-cache.json").read_text())
        if cache != {"commands": {"check": "just check"}}:
            self.problems.append(f"repo-cache.json wrong: {cache}")
        if (wt / ".claude" / "project.yaml").read_text() != "commands: {}\n":
            self.problems.append("project.yaml wrong")
        plan_path = Path(cmd[2].split(" ", 1)[1])
        if not plan_path.read_text().startswith("# plan"):
            self.problems.append("plan not copied")
        if not (wt / "README").exists():
            self.problems.append("worktree not at base_sha")
        head = subprocess.run(["git", "-C", str(wt), "symbolic-ref", "-q", "HEAD"], capture_output=True, text=True)
        if head.returncode != 0:
            self.problems.append("worktree is on a detached HEAD")
        # The real command makes its own feature branch; the runner must delete it afterwards.
        subprocess.run(["git", "-C", str(wt), "switch", "-q", "-c", "bench-sample-impl"], check=True)
        # Like the real command: one commit per round-1 unit with a Unit-Id trailer, and a
        # prose-only final message, so the runner must take the count from the commits.
        for unit in ("unit-1", "unit-2", "unit-3"):
            (wt / f"{unit}.txt").write_text(unit + "\n")
            _git(wt, "add", f"{unit}.txt")
            _git(wt, "commit", "-q", "-m", f"{unit}\n\nUnit-Id: {unit}")
        cid = f"cmd-{n}"
        lines = [_ev("command.begin", cid, command="implement-with-haiku", cwd=str(wt))]
        lines += [_ev("stage.end", cid, **e) for e in self.stage_events]
        lines.append(_ev("command.end", cid, command="implement-with-haiku", outcome={"status": "success"}))
        with open(self.log, "a") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")
        stdout = json.dumps({"is_error": False, "result": "Done: three parallel units applied.", "session_id": f"sess-{n}"})
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")


def test_run_batch_end_to_end_with_fake_claude():
    """run_batch creates a worktree per run, calls claude once each, writes valid <batch>-<n>.json, and cleans up."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        repo, fixture_dir, base_sha = _make_bench_repo(tmp)
        log = tmp / "events.jsonl"
        # A pre-existing event for the same command id the fake will use: must not be read (offset slicing).
        log.write_text(json.dumps(_ev("stage.end", "cmd-1", stage="fanout", elapsed_seconds=999)) + "\n")
        fake = FakeClaude(log)
        out = tmp / "out"
        records = mod.run_batch(
            repo=repo, fixture_dir=fixture_dir, batch="before", runs=2, out_dir=out,
            tooling_sha=base_sha, telemetry_log=log, runner=fake, bench_dir=tmp / "bench",
            projects_root=tmp / "projects",
        )
        if fake.problems:
            return False, f"fake claude saw problems: {fake.problems}"
        if len(fake.calls) != 2:
            return False, f"claude should be called once per run, got {len(fake.calls)}"
        for call in fake.calls:
            if call["cmd"][3:] != ["--output-format", "json", "--permission-mode", "bypassPermissions",
                                   "--model", "sonnet", "--append-system-prompt", mod.BENCH_STEER]:
                return False, f"wrong flags: {call['cmd']}"
            if Path(call["cwd"]).exists():
                return False, f"worktree {call['cwd']} was not removed"
        if fake.calls[0]["cwd"] == fake.calls[1]["cwd"]:
            return False, "each run should get a fresh worktree"
        files = sorted(p.name for p in out.iterdir())
        if files != ["before-1.json", "before-2.json"]:
            return False, f"expected before-1.json and before-2.json, got {files}"
        for rec in records:
            if not rec["valid"]:
                return False, f"run should be valid, got {rec['invalid_reasons']}"
            if rec["stages"] != {"fanout": 12.5}:
                return False, f"stages should come from this run's telemetry only, got {rec['stages']}"
            if not (rec["wall_seconds"] > 0 and rec["units"] == 3 and rec["outcome"] == "success"):
                return False, f"bad record fields: {rec}"
            if rec["base_sha"] != base_sha or rec["claude_flags"] != list(mod.CLAUDE_FLAGS):
                return False, f"record missing provenance: {rec}"
        listed = subprocess.run(
            ["git", "-C", str(repo), "worktree", "list", "--porcelain"], capture_output=True, text=True
        ).stdout
        if listed.count("worktree ") != 1:
            return False, f"temporary worktrees left registered: {listed}"
        branches = subprocess.run(
            ["git", "-C", str(repo), "for-each-ref", "--format=%(refname:short)", "refs/heads"],
            capture_output=True, text=True, check=True,
        ).stdout.split()
        if len(branches) != 1:
            return False, f"branches created during the runs were left behind: {branches}"
        try:
            mod.run_batch(
                repo=repo, fixture_dir=fixture_dir, batch="before", runs=1, out_dir=out,
                tooling_sha=base_sha, telemetry_log=log, runner=fake, bench_dir=tmp / "bench",
            projects_root=tmp / "projects",
            )
        except ValueError as e:
            if "refusing to overwrite" not in str(e):
                return False, f"unexpected error on rerun: {e}"
        else:
            return False, "run_batch overwrote existing run records"
    return True, ""


def test_failed_branch_listing_keeps_the_commands_branch():
    """If the branches cannot be listed beforehand, no branch can be called new, so only bench-run-* is deleted."""
    mod = _load_bench_module()
    real_run = subprocess.run
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        repo, fixture_dir, base_sha = _make_bench_repo(tmp)
        log = tmp / "events.jsonl"
        log.write_text("")
        calls = {"listed": 0}

        def failing_listing(cmd, *args, **kwargs):
            if "for-each-ref" in cmd:
                calls["listed"] += 1
                return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="boom")
            return real_run(cmd, *args, **kwargs)

        fake = FakeClaude(log)
        mod.subprocess.run = failing_listing
        try:
            mod.run_batch(repo=repo, fixture_dir=fixture_dir, batch="before", runs=1, out_dir=tmp / "out",
                          tooling_sha=base_sha, telemetry_log=log, runner=fake, bench_dir=tmp / "bench",
                          projects_root=tmp / "projects")
        finally:
            mod.subprocess.run = real_run
        if not calls["listed"]:
            return False, "the branch listing was never made to fail"
        branches = real_run(["git", "-C", str(repo), "for-each-ref", "--format=%(refname:short)", "refs/heads"],
                            capture_output=True, text=True, check=True).stdout.split()
        if "bench-sample-impl" not in branches or any(b.startswith("bench-run-") for b in branches):
            return False, f"wrong branches kept: {branches}"
    return True, ""


def test_units_from_commits_counts_distinct_unit_id_trailers():
    """units_from_commits counts distinct Unit-Id trailers since base; None when there are none."""
    import tempfile
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d)
        _git(repo, "init", "-q")
        (repo / "f").write_text("0\n")
        _git(repo, "add", "f")
        _git(repo, "commit", "-q", "-m", "base")
        base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        if mod.units_from_commits(repo, base) is not None:
            return False, "no commits since base should give None"
        for i, msg in enumerate(["u1\n\nUnit-Id: unit-1", "u2\n\nUnit-Id: unit-2",
                                 "u2 again\n\nUnit-Id: unit-2", "gate fix", "u3\n\nUnit-Id: unit-3",
                                 "u4\n\nUnit-Id: unit-4\n\nCo-Authored-By: x <x@example.com>"]):
            (repo / "f").write_text(f"{i + 1}\n")
            _git(repo, "commit", "-q", "-am", msg)
        got = mod.units_from_commits(repo, base)
        if got != 4:
            return False, f"want 4 distinct Unit-Id lines (one outside the trailer block), got {got!r}"
        if mod.units_from_commits(repo, "0" * 40) is not None:
            return False, "a bad base sha should give None"
    return True, ""


def test_run_batch_swept_stage_record_is_invalid():
    """A run whose telemetry has an interrupted stage is written but marked invalid with the swept reason."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        repo, fixture_dir, base_sha = _make_bench_repo(tmp)
        log = tmp / "events.jsonl"
        fake = FakeClaude(log, stage_events=[
            {"stage": "fanout", "elapsed_seconds": 5, "outcome": {"status": "interrupted"}, "swept": True},
        ])
        records = mod.run_batch(
            repo=repo, fixture_dir=fixture_dir, batch="after", runs=1, out_dir=tmp / "out",
            tooling_sha=base_sha, telemetry_log=log, runner=fake, bench_dir=tmp / "bench",
            projects_root=tmp / "projects",
        )
        written = json.loads((tmp / "out" / "after-1.json").read_text())
    if records[0]["valid"] or "swept/interrupted stage" not in records[0]["invalid_reasons"]:
        return False, f"expected an invalid record with the swept reason, got {records[0]['invalid_reasons']}"
    if written["valid"]:
        return False, "the written record should be marked invalid too"
    return True, ""


def test_run_cli_rejects_bad_tooling_sha_without_running():
    """The run subcommand exits non-zero on a malformed --tooling-sha before creating any worktree."""
    with tempfile.TemporaryDirectory() as tmpdir:
        out = Path(tmpdir) / "out"
        code, stdout, stderr = run_bench_script([
            "run", "--tooling-sha", "not-a-sha", "--batch", "before", "--out", str(out),
            "--telemetry-log", str(Path(tmpdir) / "events.jsonl"),
        ])
        if code == 0:
            return False, "run with a bad tooling sha must exit non-zero"
        if "tooling-sha" not in stderr or out.exists():
            return False, f"expected a tooling-sha error and no output dir, got stderr={stderr!r}"
    return True, ""


# ---------------------------------------------------------------------------
# Measurement hardening: pinning, transcripts, derived metrics, comparability
# ---------------------------------------------------------------------------

def _ts(seconds):
    """An ISO-8601 UTC timestamp `seconds` after a fixed epoch."""
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _use(ts, use_id, name, inp):
    return {"timestamp": _ts(ts), "message": {"content": [{"type": "tool_use", "id": use_id, "name": name, "input": inp}]}}


def _result(ts, use_id):
    return {"timestamp": _ts(ts), "message": {"content": [{"type": "tool_result", "tool_use_id": use_id}]}}


def _write_transcript(projects_root, session_id, entries, subagents=()):
    """Write <projects_root>/proj/<sid>.jsonl and its subagents/<id>.{jsonl,meta.json}; return the path."""
    proj = projects_root / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    path = proj / f"{session_id}.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\nnot json\n")
    sub = proj / session_id / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    for agent_id, meta, start, end in subagents:
        (sub / f"{agent_id}.meta.json").write_text(json.dumps(meta))
        (sub / f"{agent_id}.jsonl").write_text(
            json.dumps({"timestamp": _ts(start)}) + "\n" + json.dumps({"timestamp": _ts(end)}) + "\n")
    return path


def test_claude_env_pins_updater_and_disables_github_tokens():
    """claude_env turns the auto-updater off, replaces both GitHub tokens, and sets no GIT_CONFIG override."""
    mod = _load_bench_module()
    env = mod.claude_env({"PATH": "/bin", "GH_TOKEN": "real", "GITHUB_TOKEN": "real"})
    if env.get("DISABLE_AUTOUPDATER") != "1":
        return False, f"auto-updater not disabled: {env}"
    if env.get("GH_TOKEN") != "bench-disabled" or env.get("GITHUB_TOKEN") != "bench-disabled":
        return False, f"GitHub tokens not replaced: {env}"
    if env.get("PATH") != "/bin":
        return False, "the caller's environment should be kept"
    if any(k.startswith("GIT_CONFIG") for k in env):
        return False, f"GIT_CONFIG overrides would reach the fixture's own tests: {env}"
    return True, ""


def test_block_push_sets_clone_pushurl_and_fetch_url_is_kept():
    """block_push points origin's push URL at the blocked URL; push_blocked sees it; the fetch URL is unchanged."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d)
        _git(repo, "init", "-q")
        _git(repo, "remote", "add", "origin", "https://example.invalid/repo.git")
        if mod.push_blocked(repo):
            return False, "a fresh clone should not report push blocked"
        mod.block_push(repo)
        mod.block_push(repo)  # idempotent
        if not mod.push_blocked(repo):
            return False, "push should be blocked after block_push"
        url = subprocess.run(["git", "-C", str(repo), "config", "--get", "remote.origin.url"],
                             capture_output=True, text=True).stdout.strip()
        if url != "https://example.invalid/repo.git":
            return False, f"fetch URL changed: {url}"
        pushed = subprocess.run(["git", "-C", str(repo), "push", "origin", "HEAD"], capture_output=True, text=True)
        if pushed.returncode == 0:
            return False, "a push should fail once blocked"
    return True, ""


def test_claude_version_reads_output_or_none():
    """claude_version returns the stripped stdout, and None on a non-zero exit or a missing binary."""
    mod = _load_bench_module()

    def ok(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout="2.1.0 (Claude Code)\n", stderr="")

    def bad(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom")

    def missing(cmd, **kw):
        raise FileNotFoundError("claude")

    got = (mod.claude_version(ok), mod.claude_version(bad), mod.claude_version(missing))
    if got != ("2.1.0 (Claude Code)", None, None):
        return False, f"got {got}"
    return True, ""


def test_serial_test_loop_heuristic():
    """A for-loop over test files or two named test files counts; one file or run_all.py does not."""
    mod = _load_bench_module()
    cases = {
        "for f in tests/test_a.py tests/test_b.py; do python3 $f; done": True,
        "python3 tests/test_a.py && python3 tests/test_b.py": True,
        "python3 tests/test_a.py": False,
        "python3 tests/run_all.py tests/test_a.py tests/test_b.py": False,
        "just check": False,
    }
    wrong = {c: e for c, e in cases.items() if mod.is_serial_test_loop(c) != e}
    if wrong:
        return False, f"misclassified: {wrong}"
    return True, ""


def test_parse_transcript_measures_ledger_tests_opus_and_agents():
    """parse_transcript times foreground ledger and serial-test calls, counts asks, scans and Opus agents."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        entries = [
            _use(0, "u1", "Bash", {"command": "python3 ~/.claude/scripts/implement-ledger.py append x"}),
            _result(4, "u1"),
            _use(10, "u2", "Bash", {"command": "python3 scripts/implement-ledger.py close"}),
            _result(13, "u2"),
            # A repeated entry without a timestamp must not count twice.
            {"message": {"content": [{"type": "tool_use", "id": "u2", "name": "Bash", "input": {}}]}},
            _use(20, "u3", "Bash", {"command": "python3 tests/test_a.py; python3 tests/test_b.py"}),
            _result(50, "u3"),
            _use(60, "u4", "Bash", {"command": "python3 tests/test_a.py tests/test_b.py", "run_in_background": True}),
            _result(90, "u4"),
            _use(100, "u5", "Bash", {"command": "python3 anti-cheat-scan.py --base x"}),
            _result(101, "u5"),
            _use(102, "u6", "AskUserQuestion", {}),
            _use(103, "u7", "Agent", {"model": "opus", "prompt": "judge"}),
            _result(200, "u7"),
        ]
        subagents = [
            ("agent-a", {"agentType": "plan-implementer", "model": "haiku", "description": "unit 1", "toolUseId": "t1"}, 0, 30),
            ("agent-b", {"agentType": "expert-reviewer", "model": "opus", "description": "judge", "toolUseId": "u7"}, 103, 200),
        ]
        path = _write_transcript(root, "sess-x", entries, subagents)
        if mod.find_transcript("sess-x", root) != path:
            return False, "find_transcript did not find the session"
        if mod.find_transcript("../etc", root) is not None:
            return False, "find_transcript must reject a path-like session id"
        got = mod.parse_transcript(path)
    expect = {"tool_calls": 7, "ledger_calls": 2, "ledger_calls_seconds": 7.0,
              "serial_test_loop_seconds": 30.0, "judge_opus_count": 1, "asks": 1, "gate_scans": 1}
    wrong = {k: (got.get(k), v) for k, v in expect.items() if got.get(k) != v}
    if wrong:
        return False, f"(got, expected): {wrong}"
    agents = {a["id"]: a for a in got["agents"]}
    if agents.get("agent-a", {}).get("seconds") != 30.0 or agents.get("agent-b", {}).get("model") != "opus":
        return False, f"bad agents: {got['agents']}"
    return True, ""


def test_derived_metrics_p6_and_sweep_share():
    """p6 is plan-sizing plus the gap before fanout, capped at round1-join; sweep share is sweeps' overrun in fanout."""
    mod = _load_bench_module()
    stages = {"plan-sizing": 40.0, "round1-join": 100.0}
    windows = {"round1-join": [[0.0, 100.0]], "fanout": [[130.0, 400.0]]}
    agents = [
        {"description": "spec-blind test author", "start": 140.0, "end": 300.0},
        {"description": "duplication sweep", "start": 140.0, "end": 380.0},
        {"description": "doc-drift sweep", "start": 150.0, "end": 350.0},
        {"description": "before fanout", "start": 10.0, "end": 999.0},
    ]
    got = mod.derived_metrics(stages, windows, agents)
    if got != {"p6_seconds": 70.0, "sweep_share_seconds": 80.0}:
        return False, f"got {got}"
    capped = mod.derived_metrics({"plan-sizing": 90.0, "round1-join": 50.0}, windows, None)
    if capped["p6_seconds"] != 50.0 or capped["sweep_share_seconds"] is not None:
        return False, f"p6 should cap at round1-join and sweep be None without agents, got {capped}"
    no_sweeps = mod.derived_metrics({}, windows, [agents[0]])
    if no_sweeps != {"p6_seconds": None, "sweep_share_seconds": 0.0}:
        return False, f"no sweeps in fanout should be 0 and p6 unmeasured, got {no_sweeps}"
    return True, ""


def test_path_signature_and_modal_path():
    """modal_path keeps the most common route when it has enough runs, and keeps all runs otherwise."""
    mod = _load_bench_module()
    transcript = {"agents": [{"type": "plan-implementer", "model": "haiku"}] * 3,
                  "judge_opus_count": 0, "asks": 0, "gate_scans": 1}
    sig = mod.path_signature(3, transcript)
    if sig != {"units": 3, "opus_judge": False, "asked": False, "gate_rescanned": False,
               "agents": {"plan-implementer:haiku": 3}}:
        return False, f"bad signature: {sig}"
    if mod.path_signature(3, None) is not None:
        return False, "no transcript should give no path"
    other = dict(sig, opus_judge=True)
    runs = [{"path": sig, "n": 1}, {"path": sig, "n": 2}, {"path": other, "n": 3}]
    kept, info = mod.modal_path(runs, 2)
    if [r["n"] for r in kept] != [1, 2] or not info["filtered"]:
        return False, f"should keep the two modal runs, got {kept} {info}"
    kept, info = mod.modal_path(runs, 3)
    if len(kept) != 3 or info["filtered"] or "diverge" not in info.get("note", ""):
        return False, f"too few on the modal path should keep all, got {info}"
    kept, info = mod.modal_path([{"n": 1}], 2)
    if len(kept) != 1 or info["unrecorded"] != 1:
        return False, f"runs without a path should all be kept, got {info}"
    return True, ""


def test_model_spelling_does_not_split_routes():
    """A full model ID and its alias are one route, in new signatures and in records already written."""
    mod = _load_bench_module()
    mixed = {"agents": [{"type": "plan-implementer", "model": "haiku"},
                        {"type": "plan-implementer", "model": "claude-haiku-4-5-20251001"}],
             "judge_opus_count": 0, "asks": 0, "gate_scans": 1}
    sig = mod.path_signature(3, mixed)
    if sig["agents"] != {"plan-implementer:haiku": 2}:
        return False, f"aliases should merge in a new signature, got {sig['agents']}"
    base = {"units": 3, "opus_judge": False, "asked": False, "gate_rescanned": False}
    old_alias = {"path": dict(base, agents={"plan-implementer:haiku": 8}), "n": 1}
    old_full = {"path": dict(base, agents={"plan-implementer:claude-haiku-4-5-20251001": 8}), "n": 2}
    if mod.path_key(old_alias) != mod.path_key(old_full):
        return False, "stored records differing only in model spelling should share a path key"
    kept, info = mod.modal_path([old_alias, old_full], 2)
    if len(kept) != 2 or info["filtered"]:
        return False, f"both runs should be on the modal path, got {info}"
    if mod.model_family("claude-opus-5-5") != "opus" or mod.model_family(None) is not None:
        return False, "model_family should map full IDs and pass None through"
    return True, ""


def test_recoverable_seconds_metric_sum_min_and_unmeasured():
    """recoverable_seconds uses a metric when named, else sums or takes the min of stages; None if unmeasured."""
    mod = _load_bench_module()
    run = {"stages": {"a": 10.0, "b": 30.0}, "metrics": {"m": 7.0, "n": None}}
    cases = [
        ({"metric": "m"}, 7.0),
        ({"metric": "n"}, None),
        ({"stages": ["a", "b"]}, 40.0),
        ({"stages": ["a", "b"], "combine": "min"}, 10.0),
        ({"stages": ["a", "missing"]}, 10.0),
        ({"stages": ["missing"]}, None),
    ]
    wrong = [(p, e, mod.recoverable_seconds(run, p)) for p, e in cases if mod.recoverable_seconds(run, p) != e]
    if wrong:
        return False, f"(proposal, expected, got): {wrong}"
    return True, ""


def test_fingerprint_rejects_mixed_runs():
    """fingerprint returns the shared keys and refuses runs made with another CLI version."""
    mod = _load_bench_module()
    a = {"claude_version": "2.0.0", "fixture_version": 2, "base_sha": VALID_SHA,
         "claude_flags": ["--model", "sonnet"], "plan_sha256": "x"}
    got = mod.fingerprint([a, dict(a)])
    if got != a:
        return False, f"got {got}"
    try:
        mod.fingerprint([a, dict(a, claude_version="2.0.1")])
    except ValueError as e:
        if "claude_version" not in str(e):
            return False, f"error should name the key: {e}"
    else:
        return False, "mixed CLI versions should be refused"
    return True, ""


def test_select_reports_unmeasured_and_fingerprint():
    """select marks a proposal no run measured as unmeasured and records the batch fingerprint."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        before_dir = Path(tmp_dir) / "before"
        rec = _bench_record(_all_stages(10.0), wall_seconds=1000.0)
        rec["claude_version"] = "2.0.0"
        _write_runs(before_dir, [rec, rec])
        code, _, stderr = run_bench_script(["select", "--before", str(before_dir)], cwd=tmp_dir)
        if code != 0:
            return False, f"select failed: {stderr}"
        selection = json.loads((before_dir / "selection.json").read_text())
    statuses = {p["id"]: p.get("status") for p in selection.get("proposals", [])}
    if statuses.get("P7") != "unmeasured":
        return False, f"P7 has no metric in these runs and should be unmeasured, got {statuses}"
    if (selection.get("fingerprint") or {}).get("claude_version") != "2.0.0":
        return False, f"fingerprint missing: {selection.get('fingerprint')}"
    return True, ""


def test_report_refuses_mismatched_fingerprints():
    """report refuses to compare a before and an after batch made with different CLI versions."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        stages = {"s1": 50.0}
        before = [dict(_bench_record(stages, 1000.0), claude_version="2.0.0") for _ in range(2)]
        after = [dict(_bench_record(stages, 900.0), claude_version="2.0.1") for _ in range(2)]
        _write_runs(tmp / "before", before)
        _write_runs(tmp / "after", after, prefix="after")
        try:
            mod.report(tmp / "before", tmp / "after", required_stages=["s1"])
        except ValueError as e:
            if "claude_version" not in str(e):
                return False, f"error should name claude_version: {e}"
            return True, ""
    return False, "report compared batches with different CLI versions"


def test_validate_record_accepts_null_expected_units():
    """With expected_units null (the medium fixture) any known unit count is valid; the key must still be present."""
    mod = _load_bench_module()
    rec = _bench_record(_all_stages())
    rec["expected_units"] = None
    rec["units"] = 5
    ok, reasons = mod.validate_record(rec)
    if not ok:
        return False, f"null expected_units with 5 units should be valid, got {reasons}"
    del rec["expected_units"]
    if mod.validate_record(rec)[0]:
        return False, "a record without the expected_units key should be invalid"
    rec["expected_units"] = None
    rec["units"] = None
    if mod.validate_record(rec)[0]:
        return False, "an unknown unit count is invalid even with null expected_units"
    return True, ""


def test_medium_fixture_verifies_and_is_selectable():
    """The medium fixture's plan hash matches, it shares the top-level proposals, and --fixture resolves it."""
    mod = _load_bench_module()
    medium = mod.fixture_dir_for("medium")
    if medium != FIXTURE_DIR / "medium" or mod.fixture_dir_for("small") != FIXTURE_DIR:
        return False, f"fixture_dir_for resolved wrong: {medium}"
    data = json.loads((medium / "fixture.json").read_text())
    small = json.loads((FIXTURE_DIR / "fixture.json").read_text())
    if data["fixture_version"] == small["fixture_version"] or data["expected_units"] is not None:
        return False, f"medium needs its own fixture_version and a null expected_units: {data}"
    try:
        mod.verify_fixture(medium, REPO_ROOT)
    except ValueError as e:
        if "plan_sha256" in str(e):
            return False, f"medium plan hash mismatch: {e}"
    if (medium / "proposals.json").exists():
        return False, "medium should share the top-level proposals.json"
    code, _, stderr = run_bench_script(["run", "--fixture", "huge", "--tooling-sha", VALID_SHA,
                                        "--batch", "before", "--runs", "1", "--out", "/nonexistent"])
    if code == 0 or "huge" not in stderr:
        return False, f"an unknown --fixture should be rejected, got {code}: {stderr}"
    return True, ""


class TranscriptFakeClaude(FakeClaude):
    """FakeClaude that also writes a session transcript under projects_root."""

    def __init__(self, log, projects_root):
        super().__init__(log)
        self.projects_root = projects_root

    def __call__(self, cmd, cwd=None, **kwargs):
        result = super().__call__(cmd, cwd=cwd, **kwargs)
        if list(cmd) != ["claude", "--version"]:
            self.env = kwargs.get("env")
            sid = json.loads(result.stdout)["session_id"]
            _write_transcript(self.projects_root, sid, [
                _use(0, "u1", "Bash", {"command": "python3 implement-ledger.py append"}),
                _result(2, "u1"),
            ])
        return result


def test_run_batch_records_provenance_and_transcript_metrics():
    """run_batch blocks pushes, passes the pinned env, and records version, plan hash, transcript metrics and path."""
    mod = _load_bench_module()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        repo, fixture_dir, base_sha = _make_bench_repo(tmp)
        log = tmp / "events.jsonl"
        fake = TranscriptFakeClaude(log, tmp / "projects")
        records = mod.run_batch(
            repo=repo, fixture_dir=fixture_dir, batch="before", runs=1, out_dir=tmp / "out",
            tooling_sha=base_sha, telemetry_log=log, runner=fake, bench_dir=tmp / "bench",
            projects_root=tmp / "projects",
        )
        if not mod.push_blocked(repo):
            return False, "run_batch should block pushes from the clone"
    rec = records[0]
    if (fake.env or {}).get("DISABLE_AUTOUPDATER") != "1":
        return False, "claude should run with the pinned environment"
    if rec.get("claude_version") != "2.0.0 (Claude Code)" or rec.get("push_blocked") is not True:
        return False, f"missing provenance: version={rec.get('claude_version')} push_blocked={rec.get('push_blocked')}"
    if not isinstance(rec.get("plan_sha256"), str) or len(rec["plan_sha256"]) != 64:
        return False, f"plan_sha256 missing: {rec.get('plan_sha256')}"
    if rec.get("ledger_calls") != 1 or (rec.get("metrics") or {}).get("ledger_calls_seconds") != 2.0:
        return False, f"transcript metrics missing: ledger_calls={rec.get('ledger_calls')} metrics={rec.get('metrics')}"
    if not isinstance(rec.get("path"), dict) or rec["path"].get("units") != 3:
        return False, f"path signature missing: {rec.get('path')}"
    return True, ""


if __name__ == "__main__":
    h = Harness("BENCH IMPLEMENT TEST SUITE")
    tests = [
        ("[Section 1] Fixture verification", [
            (test_fixture_exists, "Fixture directory and files exist"),
            (test_fixture_structure_valid, "fixture.json has required structure"),
            (test_fixture_plan_sha256_mismatch, "tampered plan.md raises plan_sha256 mismatch"),
            (test_targeted_stages_match_shipped_proposals, "targeted stages match shipped proposals"),
        ]),
        ("[Section 2] Selection logic", [
            (test_selection_dropped_never_qualifies, "Dropped proposal never qualifies and cites its record"),
            (test_selection_candidate_qualifies_at_5_percent, "Candidate at 5% of wall total qualifies on share"),
            (test_selection_candidate_qualifies_at_min_seconds, "Candidate at min_seconds (180s) qualifies"),
            (test_selection_candidate_does_not_qualify_below_threshold, "Candidate below both bars does not qualify"),
            (test_select_default_proposals_resolve_from_fixture_dir_not_cwd, "select resolves default proposals from fixture dir"),
            (test_select_malformed_run_file_is_skipped_without_traceback, "select skips malformed run file without traceback"),
            (test_select_one_valid_run_error_reports_valid_count, "select with one valid run states the valid count"),
            (test_select_revalidates_records_marked_valid, "select re-validates records marked valid"),
            (test_share_rule_at_exactly_five_percent_qualifies, "share rule: exactly 5% qualifies"),
            (test_share_rule_just_below_five_percent_does_not_qualify, "share rule: just below 5% does not qualify"),
        ]),
        ("[Section 3] Record validity", [
            (test_validate_record_accepts_full_record_and_rejects_empty_stages, "validate_record rejects empty stages"),
            (test_validate_record_rejects_bool_where_int_required, "validate_record rejects bool where int required"),
            (test_validate_record_requires_proposal_targeted_stages, "validate_record requires proposal-targeted stages"),
            (test_validate_record_requires_positive_wall_seconds, "validate_record requires positive wall_seconds"),
            (test_validate_record_flags_unknown_units_and_bad_outcome, "validate_record flags unknown units and bad outcome"),
        ]),
        ("[Section 4] Report", [
            (test_report_total_uses_wall_seconds_and_skips_invalid, "report total uses wall_seconds and skips invalid"),
        ]),
        ("[Section 5] Run pipeline", [
            (test_build_claude_command_exact_flags, "claude command has exact flags"),
            (test_read_new_events_reads_only_after_offset, "telemetry read starts at the recorded offset"),
            (test_summarize_picks_command_by_cwd_and_sums_stages, "telemetry: command picked by cwd, stages summed"),
            (test_summarize_swept_or_interrupted_stage_is_invalid, "telemetry: swept/interrupted stage is invalid"),
            (test_outcome_and_units_parsing, "claude output, UNITS and outcome parsing"),
            (test_units_from_commits_counts_distinct_unit_id_trailers, "unit count from Unit-Id trailers"),
            (test_run_batch_end_to_end_with_fake_claude, "run_batch end to end with fake claude"),
            (test_run_batch_swept_stage_record_is_invalid, "run_batch marks swept run invalid"),
            (test_run_cli_rejects_bad_tooling_sha_without_running, "run CLI rejects bad tooling sha"),
        ]),
        ("[Section 6] Measurement hardening", [
            (test_claude_env_pins_updater_and_disables_github_tokens, "claude_env pins the updater and disables tokens"),
            (test_block_push_sets_clone_pushurl_and_fetch_url_is_kept, "block_push blocks pushes, keeps fetch"),
            (test_claude_version_reads_output_or_none, "claude_version reads output or None"),
            (test_serial_test_loop_heuristic, "serial test loop heuristic"),
            (test_parse_transcript_measures_ledger_tests_opus_and_agents, "parse_transcript measures the run"),
            (test_derived_metrics_p6_and_sweep_share, "derived metrics: p6 and sweep share"),
            (test_path_signature_and_modal_path, "path signature and modal path"),
            (test_model_spelling_does_not_split_routes, "model spelling does not split routes"),
            (test_recoverable_seconds_metric_sum_min_and_unmeasured, "recoverable_seconds: metric, sum, min, unmeasured"),
            (test_fingerprint_rejects_mixed_runs, "fingerprint rejects mixed runs"),
            (test_select_reports_unmeasured_and_fingerprint, "select reports unmeasured and fingerprint"),
            (test_report_refuses_mismatched_fingerprints, "report refuses mismatched fingerprints"),
            (test_validate_record_accepts_null_expected_units, "validate_record accepts null expected_units"),
            (test_failed_branch_listing_keeps_the_commands_branch, "a failed branch listing deletes no other branch"),
            (test_medium_fixture_verifies_and_is_selectable, "medium fixture verifies and is selectable"),
            (test_run_batch_records_provenance_and_transcript_metrics, "run_batch records provenance and transcript metrics"),
        ]),
    ]
    for section, cases in tests:
        print(section)
        for fn, name in cases:
            try:
                passed, msg = fn()
            except Exception as e:  # report, don't abort the suite
                passed, msg = False, f"{type(e).__name__}: {e}"
            h.test_result(name, passed, msg)
        print()

    h.summarize_and_exit()
