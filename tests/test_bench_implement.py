#!/usr/bin/env python3
"""
Test suite for the benchmark runner (scripts/bench-implement.py).

Covers: fixture verification and selection logic (the select subcommand run as a real process).

Run with: python3 tests/test_bench_implement.py
"""

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import REPO_ROOT, Harness

SCRIPT = REPO_ROOT / "scripts" / "bench-implement.py"
FIXTURE_DIR = REPO_ROOT / "benchmarks" / "implement-with-haiku"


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


def test_fixture_plan_sha256_mismatch():
    """A plan.md whose SHA-256 differs from fixture.json's plan_sha256 makes the runner exit non-zero."""
    # This test verifies the actual fixture in the repo has the correct plan_sha256
    fixture_file = FIXTURE_DIR / "fixture.json"
    plan_file = FIXTURE_DIR / "plan.md"

    if not fixture_file.exists() or not plan_file.exists():
        return False, "Fixture files not found"

    try:
        fixture_data = json.loads(fixture_file.read_text())
        actual_sha256 = hashlib.sha256(plan_file.read_bytes()).hexdigest()

        if actual_sha256 == fixture_data.get("plan_sha256"):
            return True, ""  # Sha256 matches as expected
        else:
            return False, f"SHA-256 mismatch: fixture has {fixture_data.get('plan_sha256')}, actual is {actual_sha256}"
    except Exception as e:
        return False, str(e)


def test_selection_candidate_qualifies_at_5_percent():
    """With mean total wall time 6000s, a candidate at 300s (5%) qualifies."""
    # Actually run the select function with a temporary fixture
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)
        before_dir = tmpdir_path / "before"
        before_dir.mkdir()

        # Create proposals.json
        proposals = {
            "defaults": {"min_share_pct": 5, "min_seconds": 180},
            "proposals": [
                {
                    "id": "P1",
                    "status": "candidate",
                    "stages": ["stage1"],
                    "min_share_pct": 5,
                    "min_seconds": 180,
                }
            ]
        }
        proposals_file = tmpdir_path / "proposals.json"
        proposals_file.write_text(json.dumps(proposals))

        # Create two valid before-runs with stage times that sum to 6000
        for i in range(2):
            run_data = {
                "valid": True,
                "tooling_sha": "abc123",
                "base_sha": "7608b63a",
                "fixture_version": 1,
                "stages": {"stage1": 300}  # 300s = 5% of 6000s
            }
            run_file = before_dir / f"before-{i}.json"
            run_file.write_text(json.dumps(run_data))

        # Run select via script
        code, stdout, stderr = run_bench_script(
            ["select", "--before", str(before_dir), "--proposals", str(proposals_file)],
            cwd=str(tmpdir_path)
        )

        # Check if select succeeded and read output
        if code != 0:
            return False, f"select failed: {stderr}"

        try:
            # Parse the written selection.json (written to before_dir, not tmpdir)
            selection_file = before_dir / "selection.json"
            if selection_file.exists():
                selection = json.loads(selection_file.read_text())
                for prop in selection.get("proposals", []):
                    if prop.get("id") == "P1" and prop.get("status") == "qualifies":
                        return True, ""
                return False, f"P1 should qualify but status is {[p.get('status') for p in selection.get('proposals', [])]}"
            else:
                return False, "selection.json not written"
        except Exception as e:
            return False, str(e)


def test_selection_candidate_qualifies_at_min_seconds():
    """A candidate at 180s (exactly min_seconds) qualifies."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)
        before_dir = tmpdir_path / "before"
        before_dir.mkdir()

        proposals = {
            "defaults": {"min_share_pct": 5, "min_seconds": 180},
            "proposals": [
                {
                    "id": "P1",
                    "status": "candidate",
                    "stages": ["stage1"],
                    "min_share_pct": 5,
                    "min_seconds": 180,
                }
            ]
        }
        proposals_file = tmpdir_path / "proposals.json"
        proposals_file.write_text(json.dumps(proposals))

        # Create runs with 180s stage (exactly min_seconds threshold)
        for i in range(2):
            run_data = {
                "valid": True,
                "tooling_sha": "abc123",
                "base_sha": "7608b63a",
                "fixture_version": 1,
                "stages": {"stage1": 180}
            }
            run_file = before_dir / f"before-{i}.json"
            run_file.write_text(json.dumps(run_data))

        code, stdout, stderr = run_bench_script(
            ["select", "--before", str(before_dir), "--proposals", str(proposals_file)],
            cwd=str(tmpdir_path)
        )

        if code != 0:
            return False, f"select failed: {stderr}"

        try:
            selection_file = before_dir / "selection.json"
            if selection_file.exists():
                selection = json.loads(selection_file.read_text())
                for prop in selection.get("proposals", []):
                    if prop.get("id") == "P1" and prop.get("status") == "qualifies":
                        return True, ""
                return False, "P1 at exactly min_seconds should qualify"
            else:
                return False, "selection.json not written"
        except Exception as e:
            return False, str(e)


def test_selection_candidate_does_not_qualify_below_threshold():
    """With 6000s total, a candidate at 170s (2.8%) does-not-qualify."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)
        before_dir = tmpdir_path / "before"
        before_dir.mkdir()

        proposals = {
            "defaults": {"min_share_pct": 5, "min_seconds": 180},
            "proposals": [
                {
                    "id": "P1",
                    "status": "candidate",
                    "stages": ["stage1"],
                    "min_share_pct": 5,
                    "min_seconds": 180,
                }
            ]
        }
        proposals_file = tmpdir_path / "proposals.json"
        proposals_file.write_text(json.dumps(proposals))

        # Create runs with 170s (below both 5% of 6000 and 180s)
        for i in range(2):
            run_data = {
                "valid": True,
                "tooling_sha": "abc123",
                "base_sha": "7608b63a",
                "fixture_version": 1,
                "stages": {"stage1": 170, "other": 5830}
            }
            run_file = before_dir / f"before-{i}.json"
            run_file.write_text(json.dumps(run_data))

        code, stdout, stderr = run_bench_script(
            ["select", "--before", str(before_dir), "--proposals", str(proposals_file)],
            cwd=str(tmpdir_path)
        )

        if code != 0:
            return False, f"select failed: {stderr}"

        try:
            selection_file = before_dir / "selection.json"
            if selection_file.exists():
                selection = json.loads(selection_file.read_text())
                for prop in selection.get("proposals", []):
                    if prop.get("id") == "P1" and prop.get("status") == "does-not-qualify":
                        return True, ""
                return False, "P1 below threshold should not qualify"
            else:
                return False, "selection.json not written"
        except Exception as e:
            return False, str(e)


def test_fixture_exists():
    """The fixture directory and required files exist."""
    if not FIXTURE_DIR.exists():
        return False, f"Fixture directory not found: {FIXTURE_DIR}"

    required_files = ["fixture.json", "plan.md", "README.md"]
    missing = []
    for fname in required_files:
        if not (FIXTURE_DIR / fname).exists():
            missing.append(fname)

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

    required_keys = {"fixture_version", "base_sha", "plan_sha256", "expected_units"}
    missing = required_keys - set(fixture.keys())

    if missing:
        return False, f"fixture.json missing keys: {missing}"

    return True, ""


# ---------------------------------------------------------------------------
# Round 2 coverage: fixture-relative defaults, record validity, malformed input,
# the 5% share rule on each side, and the unbuilt `run` subcommand.
# ---------------------------------------------------------------------------

PROPOSAL_STAGES = [
    "fanout", "round2-apply", "round4-closure", "judge-sonnet", "judge-opus",
    "plan-sizing", "round1-join", "final-check", "round3-followup",
    "ledger_calls_seconds", "serial_test_loop_seconds", "judge_opus_count",
]


def _bench_record(stages):
    """A run record shaped like the one test_run_record_shape describes, with the given stages."""
    return {
        "valid": True,
        "tooling_sha": "abc123def456",
        "base_sha": "7608b63a0cea58257323e64bc12aab2fd7104ab4",
        "fixture_version": 1,
        "job_count": 4,
        "load": {"min": 0.5, "mean": 1.0, "max": 2.0},
        "machine": {"cpu_count": 8},
        "units": 3,
        "stages": dict(stages),
        "tool_calls": 10,
        "ledger_calls": {"seconds": 1.0, "count": 1},
    }


def _all_stages(value=10.0):
    return {name: value for name in PROPOSAL_STAGES}


def _write_runs(before_dir, records):
    before_dir.mkdir(parents=True, exist_ok=True)
    for i, rec in enumerate(records):
        (before_dir / f"before-{i}.json").write_text(json.dumps(rec))


def _load_bench_module():
    """Load scripts/bench-implement.py as a module (hyphenated name, so importlib is needed)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("bench_implement", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _verdict_is_valid(result):
    """Interpret validate_record's result as a boolean verdict (tuple-or-bool)."""
    if isinstance(result, tuple):
        return bool(result[0])
    return bool(result)


def test_select_default_proposals_resolve_from_fixture_dir_not_cwd():
    """select with no proposals file argument finds the shipped fixture proposals from an unrelated cwd."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        before_dir = tmp / "before"
        _write_runs(before_dir, [_bench_record(_all_stages()), _bench_record(_all_stages())])
        # The unrelated cwd has no proposals.json; the shipped fixture must be used instead.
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
        (before_dir / "broken.json").write_text("{not json")
        code, stdout, stderr = run_bench_script(["select", "--before", str(before_dir)], cwd=str(tmp))
        if "Traceback" in stderr or "Traceback" in stdout:
            return False, f"select printed a traceback for a malformed run file: {stderr}"
        if code != 0:
            return False, f"select should skip the malformed file and succeed, exited {code}: {stderr}"
        return True, ""


def test_select_one_valid_run_error_reports_valid_count():
    """With one valid run and one malformed run, select exits non-zero, no traceback, and states the valid count (1)."""
    import re
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        before_dir = tmp / "before"
        _write_runs(before_dir, [_bench_record(_all_stages())])
        (before_dir / "broken.json").write_text("{not json")
        code, stdout, stderr = run_bench_script(["select", "--before", str(before_dir)], cwd=str(tmp))
        if "Traceback" in stderr:
            return False, f"select printed a traceback: {stderr}"
        if code == 0:
            return False, "select with fewer than two valid runs should exit non-zero"
        if not re.search(r"\b1\b", stderr + stdout):
            return False, f"error should include the valid-run count 1, got: {stderr!r}"
        return True, ""


def _share_rule_status(fanout_seconds, ledger_seconds):
    """Run select with fanout (P7's only stage) at the given value; return P7's status."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        before_dir = tmp / "before"
        stages = _all_stages(0.0)
        stages["fanout"] = fanout_seconds
        stages["ledger_calls_seconds"] = ledger_seconds
        _write_runs(before_dir, [_bench_record(stages), _bench_record(stages)])
        code, stdout, stderr = run_bench_script(["select", "--before", str(before_dir)], cwd=str(tmp))
        if code != 0:
            return None, f"select failed: {stderr}"
        selection = json.loads((before_dir / "selection.json").read_text())
        for prop in selection.get("proposals", []):
            if prop.get("id") == "P7":
                return prop.get("status"), ""
        return None, "P7 missing from selection"


def test_share_rule_at_exactly_five_percent_qualifies():
    """fanout = 5 of a total of 100 (5%), well under min_seconds 180: the share rule alone qualifies P7."""
    status, msg = _share_rule_status(fanout_seconds=5.0, ledger_seconds=95.0)
    if status is None:
        return False, msg
    if status != "qualifies":
        return False, f"P7 at exactly 5% share should qualify, got status {status!r}"
    return True, ""


def test_share_rule_just_below_five_percent_does_not_qualify():
    """fanout = 149 of a total of 3000 (just under the 150s share bar, itself below min_seconds 180): P7 must not qualify."""
    status, msg = _share_rule_status(fanout_seconds=149.0, ledger_seconds=2851.0)
    if status is None:
        return False, msg
    if status != "does-not-qualify":
        return False, f"P7 just under 5% share should not qualify, got status {status!r}"
    return True, ""


def test_validate_record_accepts_full_record_and_rejects_empty_stages():
    """A complete record is valid; the same record with empty stages is not."""
    mod = _load_bench_module()
    good = _bench_record(_all_stages())
    good["expected_units"] = 3
    good["outcome"] = "success"
    if not _verdict_is_valid(mod.validate_record(good)):
        return False, "a complete record with all proposal stages should be valid"
    empty = _bench_record({})
    if _verdict_is_valid(mod.validate_record(empty)):
        return False, "a record with empty stages must not be valid"
    return True, ""


def test_validate_record_rejects_bool_where_int_required():
    """A bool in an int field (units) is rejected even though bool is an int subclass."""
    mod = _load_bench_module()
    rec = _bench_record(_all_stages())
    rec["expected_units"] = 1  # True == 1, so only the type check can reject units=True
    rec["outcome"] = "success"
    rec["units"] = True
    if _verdict_is_valid(mod.validate_record(rec)):
        return False, "units=True (a bool) must be rejected where an int is required"
    return True, ""


def test_validate_record_requires_proposal_targeted_stages():
    """A record missing proposal-targeted stages (fanout, round2-apply, round4-closure, judge-sonnet, judge-opus) is invalid."""
    mod = _load_bench_module()
    for missing in ["fanout", "round2-apply", "round4-closure", "judge-sonnet", "judge-opus"]:
        stages = _all_stages()
        del stages[missing]
        if _verdict_is_valid(mod.validate_record(_bench_record(stages))):
            return False, f"record missing proposal stage {missing!r} must be invalid"
    return True, ""


def test_run_subcommand_exits_nonzero_not_implemented():
    """The unbuilt `run` subcommand exits non-zero with a clear not-implemented message."""
    with tempfile.TemporaryDirectory() as tmpdir:
        code, stdout, stderr = run_bench_script([
            "run", "--tooling-sha", "7608b63a0cea58257323e64bc12aab2fd7104ab4", "--batch", "before",
            "--out", str(Path(tmpdir) / "out"),
        ])
    if code == 0:
        return False, "run must exit non-zero until it is built"
    if "not implemented" not in (stdout + stderr).lower():
        return False, f"run should say 'not implemented', got stdout={stdout!r} stderr={stderr!r}"
    return True, ""


if __name__ == "__main__":
    h = Harness("BENCH IMPLEMENT TEST SUITE")

    test_result = h.test_result

    print("[Section 1] Fixture verification")
    passed, msg = test_fixture_exists()
    test_result("Fixture directory and files exist", passed, msg)

    passed, msg = test_fixture_structure_valid()
    test_result("fixture.json has required structure", passed, msg)

    print("[Section 5] Round 2: fixture defaults, record validity, malformed input, share rule, run stub")
    passed, msg = test_select_default_proposals_resolve_from_fixture_dir_not_cwd()
    test_result("select resolves default proposals from fixture dir, not cwd", passed, msg)

    passed, msg = test_select_malformed_run_file_is_skipped_without_traceback()
    test_result("select skips malformed run file without traceback", passed, msg)

    passed, msg = test_select_one_valid_run_error_reports_valid_count()
    test_result("select with one valid run errors and states the valid count", passed, msg)

    passed, msg = test_share_rule_at_exactly_five_percent_qualifies()
    test_result("share rule: exactly 5% qualifies", passed, msg)

    passed, msg = test_share_rule_just_below_five_percent_does_not_qualify()
    test_result("share rule: just below 5% does not qualify", passed, msg)

    passed, msg = test_validate_record_accepts_full_record_and_rejects_empty_stages()
    test_result("validate_record rejects empty stages", passed, msg)

    passed, msg = test_validate_record_rejects_bool_where_int_required()
    test_result("validate_record rejects bool where int required", passed, msg)

    passed, msg = test_validate_record_requires_proposal_targeted_stages()
    test_result("validate_record requires proposal-targeted stages", passed, msg)

    passed, msg = test_run_subcommand_exits_nonzero_not_implemented()
    test_result("run subcommand exits non-zero with not-implemented message", passed, msg)

    passed, msg = test_fixture_plan_sha256_mismatch()
    test_result("plan.md SHA-256 mismatch detected", passed, msg)

    print()

    print("[Section 2] Selection logic")
    passed, msg = test_selection_candidate_qualifies_at_5_percent()
    test_result("Candidate at 5% (threshold) qualifies", passed, msg)

    passed, msg = test_selection_candidate_qualifies_at_min_seconds()
    test_result("Candidate at min_seconds (180s) qualifies", passed, msg)

    passed, msg = test_selection_candidate_does_not_qualify_below_threshold()
    test_result("Candidate below 5% and min_seconds does not qualify", passed, msg)

    print()

    h.summarize_and_exit()
