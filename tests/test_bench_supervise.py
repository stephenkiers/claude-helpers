#!/usr/bin/env python3
"""
Test suite for the benchmark supervisor (scripts/bench-supervise.py).

Drives Supervisor.run with a fake runner that stands in for both
`bench-implement.py run` and the `claude -p` heal agent, against a real temp git
repo, so the frozen-code checks run for real. No test calls the real claude CLI.

Run with: python3 tests/test_bench_supervise.py
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import REPO_ROOT, Harness

SCRIPT = REPO_ROOT / "scripts" / "bench-supervise.py"


def load_module():
    spec = importlib.util.spec_from_file_location("bench_supervise", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = load_module()


def make_repo(root: Path) -> tuple:
    repo = root / "repo"
    repo.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(repo)] + args, check=True)
    (repo / "README").write_text("x\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    return repo, sha


class FakeRunner:
    """bench_results: list of "valid" | "invalid" | "norecord" consumed per bench call.
    heal_replies: list of reply texts consumed per heal call. heal_side_effect(repo) runs on each heal."""

    def __init__(self, bench_results, heal_replies=(), heal_side_effect=None, repo=None):
        self.bench_results = list(bench_results)
        self.heal_replies = list(heal_replies)
        self.heal_side_effect = heal_side_effect
        self.repo = repo
        self.bench_calls = []
        self.heal_prompts = []

    def __call__(self, cmd, **kwargs):
        if cmd[0] == "pgrep":
            return subprocess.CompletedProcess(cmd, 1, "", "")
        if cmd[0] == "claude":
            self.heal_prompts.append(cmd[2])
            if self.heal_side_effect:
                self.heal_side_effect(self.repo)
            reply = self.heal_replies.pop(0) if self.heal_replies else ""
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"result": reply}), "")
        # bench-implement.py run ... --out <dir>
        out = Path(cmd[cmd.index("--out") + 1])
        self.bench_calls.append(out)
        result = self.bench_results.pop(0)
        if result == "norecord":
            return subprocess.CompletedProcess(cmd, 1, "", "Error: claude exploded")
        rec = {"valid": result == "valid", "wall_seconds": 100.0,
               "invalid_reasons": [] if result == "valid" else ["swept/interrupted stage"]}
        (out / "before-1.json").write_text(json.dumps(rec))
        return subprocess.CompletedProcess(cmd, 0 if result == "valid" else 1, "", "")


def supervisor(root, repo, sha, runner, **kw):
    params = dict(repo=repo, out_dir=root / "out", batch="before", runs=2, max_attempts=3,
                  tooling_sha=sha, runner=runner)
    params.update(kw)
    return mod.Supervisor(**params)


def status(root):
    return json.loads((root / "out" / "supervisor-status.json").read_text())


def test_two_valid_runs_complete_without_heal():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        fake = FakeRunner(["valid", "valid"], repo=repo)
        rc = supervisor(root, repo, sha, fake).run()
        if rc != 0 or status(root)["state"] != "done":
            return False, f"expected done/0, got {rc} {status(root)}"
        for n in (1, 2):
            rec = json.loads((root / "out" / f"before-{n}.json").read_text())
            if rec["supervisor"]["slot"] != n or rec["supervisor"]["attempt"] != 1:
                return False, f"bad supervisor fields in slot {n}: {rec['supervisor']}"
        if fake.heal_prompts:
            return False, "heal must not run when every run is valid"
    return True, "ok"


def test_invalid_run_heals_then_retries():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        fake = FakeRunner(["invalid", "valid", "valid"], heal_replies=["cleaned up\nHEAL: retry removed stale worktree"], repo=repo)
        rc = supervisor(root, repo, sha, fake).run()
        if rc != 0:
            return False, f"expected 0, got {rc}: {status(root)}"
        if len(fake.heal_prompts) != 1 or "swept/interrupted stage" not in fake.heal_prompts[0]:
            return False, "heal should run once and receive the failure reasons"
        rec = json.loads((root / "out" / "before-1.json").read_text())
        if rec["supervisor"]["attempt"] != 2:
            return False, f"slot 1 should be satisfied by attempt 2, got {rec['supervisor']}"
        if not (root / "out" / "attempts" / "before-1-a1" / "heal.json").exists():
            return False, "heal reply should be saved in the failed attempt's directory"
    return True, "ok"


def test_stops_after_max_attempts():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        fake = FakeRunner(["invalid", "norecord", "invalid"], heal_replies=["HEAL: retry a", "HEAL: retry b"], repo=repo)
        rc = supervisor(root, repo, sha, fake).run()
        st = status(root)
        if rc != 1 or st["state"] != "stopped" or "slot 1 failed 3" not in st["message"]:
            return False, f"expected stop after 3 attempts, got {rc} {st}"
        if len(fake.bench_calls) != 3 or (root / "out" / "before-1.json").exists():
            return False, "exactly 3 attempts and no final record expected"
    return True, "ok"


def test_heal_that_changes_code_stops_the_batch():
    def touch_repo(repo):
        (repo / "hack.py").write_text("x = 1\n")

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        fake = FakeRunner(["invalid", "valid"], heal_replies=["HEAL: retry patched it"], heal_side_effect=touch_repo, repo=repo)
        rc = supervisor(root, repo, sha, fake).run()
        st = status(root)
        if rc != 1 or "code under test changed" not in st["message"]:
            return False, f"expected stop on changed code, got {rc} {st}"
        if len(fake.bench_calls) != 1:
            return False, "no run may start after the code changed"
    return True, "ok"


def test_heal_stop_or_missing_verdict_stops():
    for reply, expect in (("HEAL: stop login expired", "login expired"), ("I fixed things", "no HEAL: line")):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo, sha = make_repo(root)
            fake = FakeRunner(["invalid", "valid", "valid"], heal_replies=[reply], repo=repo)
            rc = supervisor(root, repo, sha, fake).run()
            st = status(root)
            if rc != 1 or expect not in st["message"]:
                return False, f"reply {reply!r}: expected stop with {expect!r}, got {rc} {st}"
    return True, "ok"


def test_refuses_to_start_on_dirty_tree_or_wrong_sha():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        fake = FakeRunner([], repo=repo)
        rc = supervisor(root, repo, "0" * 40, fake).run()
        if rc != 2 or "expected tooling sha" not in status(root)["message"]:
            return False, f"wrong sha should refuse with 2, got {rc} {status(root)}"
        (repo / "dirty").write_text("x")
        rc = supervisor(root, repo, sha, fake).run()
        if rc != 2 or "not clean" not in status(root)["message"] or fake.bench_calls:
            return False, f"dirty tree should refuse with 2 before any run, got {rc} {status(root)}"
    return True, "ok"


def test_resume_skips_slots_with_valid_records():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        (root / "out").mkdir()
        (root / "out" / "before-1.json").write_text(json.dumps({"valid": True, "wall_seconds": 5}))
        fake = FakeRunner(["valid"], repo=repo)
        rc = supervisor(root, repo, sha, fake).run()
        if rc != 0 or len(fake.bench_calls) != 1 or "before-2-a1" not in str(fake.bench_calls[0]):
            return False, f"resume should only run slot 2, got rc {rc}, calls {fake.bench_calls}"
    return True, "ok"


def test_no_heal_retries_without_calling_claude():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        fake = FakeRunner(["invalid", "valid", "valid"], repo=repo)
        rc = supervisor(root, repo, sha, fake, heal=False).run()
        if rc != 0 or fake.heal_prompts or len(fake.bench_calls) != 3:
            return False, f"--no-heal should retry plainly, got rc {rc}, heals {len(fake.heal_prompts)}"
    return True, "ok"


def test_cli_rejects_out_dir_inside_repo():
    r = subprocess.run([sys.executable, str(SCRIPT), "--batch", "before", "--out", str(REPO_ROOT / "bench-out")],
                       capture_output=True, text=True)
    if r.returncode != 2 or "outside the repo" not in r.stderr:
        return False, f"expected argparse error, got {r.returncode}: {r.stderr[-300:]}"
    if (REPO_ROOT / "bench-out").exists():
        return False, "must not create the out dir"
    return True, "ok"


def test_parse_heal_verdict_takes_last_line():
    if mod.parse_heal_verdict("HEAL: stop a\nmore\nHEAL: retry fixed it") != ("retry", "fixed it"):
        return False, "last HEAL: line should win"
    if mod.parse_heal_verdict(None)[0] != "stop":
        return False, "no reply is a stop"
    return True, "ok"


if __name__ == "__main__":
    h = Harness("BENCH SUPERVISE TEST SUITE")
    tests = [
        ("[Section 1] Supervisor loop", [
            (test_two_valid_runs_complete_without_heal, "two valid runs complete without heal"),
            (test_invalid_run_heals_then_retries, "invalid run heals then retries"),
            (test_stops_after_max_attempts, "stops after max attempts"),
            (test_heal_that_changes_code_stops_the_batch, "heal that changes code stops the batch"),
            (test_heal_stop_or_missing_verdict_stops, "heal stop or missing verdict stops"),
            (test_refuses_to_start_on_dirty_tree_or_wrong_sha, "refuses to start on dirty tree or wrong sha"),
            (test_resume_skips_slots_with_valid_records, "resume skips valid slots"),
            (test_no_heal_retries_without_calling_claude, "--no-heal retries without claude"),
        ]),
        ("[Section 2] CLI and parsing", [
            (test_cli_rejects_out_dir_inside_repo, "CLI rejects out dir inside repo"),
            (test_parse_heal_verdict_takes_last_line, "heal verdict parsing"),
        ]),
    ]
    for section, cases in tests:
        print(section)
        for fn, name in cases:
            try:
                passed, msg = fn()
            except Exception as e:
                passed, msg = False, f"{type(e).__name__}: {e}"
            h.test_result(name, passed, msg)
        print()
    h.summarize_and_exit()
