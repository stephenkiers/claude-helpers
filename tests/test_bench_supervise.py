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


def make_repo(root: Path, name: str = "repo") -> tuple:
    repo = root / name / "worktrees" / "main"
    repo.mkdir(parents=True)
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(repo)] + args, check=True)
    (repo / "README").write_text(name + "\n")
    (repo / "commands").mkdir()
    (repo / "commands" / "implement-with-haiku.md").write_text(name + "\n")
    (repo / "commands" / "only-here.md").write_text(name + "\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    return repo, sha


class FakeRunner:
    """Stands in for every subprocess the supervisor runs.

    bench_results: "valid" | "invalid" | "norecord" consumed per bench call.
    heal_replies: reply texts consumed per heal call; heal_side_effect(repo) runs on each heal.
    versions: `claude --version` outputs consumed per call (the last one repeats).
    install(checkout) links claude_home/commands/*.md into the checkout unless link=False."""

    def __init__(self, bench_results, heal_replies=(), heal_side_effect=None, repo=None,
                 claude_home=None, versions=("2.0.0 (Claude Code)",), link=True):
        self.bench_results = list(bench_results)
        self.heal_replies = list(heal_replies)
        self.heal_side_effect = heal_side_effect
        self.repo = repo
        self.claude_home = claude_home
        self.versions = list(versions)
        self.link = link
        self.bench_calls = []
        self.bench_batches = []
        self.heal_prompts = []
        self.installs = []

    def __call__(self, cmd, **kwargs):
        if cmd[0] == "pgrep":
            return subprocess.CompletedProcess(cmd, 1, "", "")
        if cmd[-1] == "--version":
            if cmd[0] == "claude":
                v = self.versions.pop(0) if len(self.versions) > 1 else self.versions[0]
                return subprocess.CompletedProcess(cmd, 0, v + "\n", "")
            return subprocess.CompletedProcess(cmd, 0, f"{cmd[0]} 1.0\n", "")
        if cmd[0].endswith("install.sh"):
            checkout = Path(kwargs["cwd"])
            self.installs.append(checkout)
            if self.link and self.claude_home is not None:
                cmds = self.claude_home / "commands"
                cmds.mkdir(parents=True, exist_ok=True)
                for f in (checkout / "commands").iterdir():
                    dest = cmds / f.name
                    if dest.is_symlink():
                        dest.unlink()
                    dest.symlink_to(f)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[0] == "claude":
            self.heal_prompts.append(cmd[2])
            if self.heal_side_effect:
                self.heal_side_effect(self.repo)
            reply = self.heal_replies.pop(0) if self.heal_replies else ""
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"result": reply}), "")
        # bench-implement.py run ... --batch <b> --out <dir>
        out = Path(cmd[cmd.index("--out") + 1])
        batch = cmd[cmd.index("--batch") + 1]
        self.bench_calls.append(out)
        self.bench_batches.append(batch)
        result = self.bench_results.pop(0)
        if result == "norecord":
            return subprocess.CompletedProcess(cmd, 1, "", "Error: claude exploded")
        rec = {"valid": result == "valid", "wall_seconds": 100.0,
               "invalid_reasons": [] if result == "valid" else ["swept/interrupted stage"]}
        (out / f"{batch}-1.json").write_text(json.dumps(rec))
        return subprocess.CompletedProcess(cmd, 0 if result == "valid" else 1, "", "")


def supervisor(root, repo, sha, runner, runs=2, **kw):
    if runner.claude_home is None:
        runner.claude_home = root / "home"
    params = dict(repo=repo, out_dir=root / "out", schedule=[("before", n) for n in range(1, runs + 1)],
                  sides={"before": mod.Side("before", repo, sha)}, max_attempts=3, runner=runner,
                  claude_home=runner.claude_home, load_fn=lambda: 0.0, sleep_fn=lambda s: None)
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
        if rc != 1 or st["state"] != "stopped" or "before-1 failed 3" not in st["message"]:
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
    if r.returncode != 2 or "--out must be outside" not in r.stderr:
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


def test_abba_schedule():
    got = mod.abba_schedule(3)
    want = [("before", 1), ("after", 1), ("after", 2), ("before", 2), ("before", 3), ("after", 3)]
    if got != want:
        return False, f"got {got}"
    return True, "ok"


def interleaved(root, fake, pairs=2, **kw):
    harness, hsha = make_repo(root, "harness")
    before, bsha = make_repo(root, "before")
    after, asha = make_repo(root, "after")
    fake.repo = harness
    fake.claude_home = root / "home"
    params = dict(repo=harness, out_dir=root / "out", schedule=mod.abba_schedule(pairs),
                  sides={"before": mod.Side("before", before, bsha), "after": mod.Side("after", after, asha)},
                  max_attempts=3, runner=fake, claude_home=fake.claude_home,
                  load_fn=lambda: 0.0, sleep_fn=lambda s: None)
    params.update(kw)
    return mod.Supervisor(**params), before, after


def test_interleaved_installs_each_side_and_prunes_the_other():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        fake = FakeRunner(["valid"] * 4)
        sup, before, after = interleaved(root, fake)
        # A link that exists only on the after side must be gone before a before run.
        orig_call = fake.__call__
        seen = []

        def spy(cmd, **kwargs):
            if "--batch" in cmd:
                link = fake.claude_home / "commands" / "only-here.md"
                seen.append((cmd[cmd.index("--batch") + 1], link.is_symlink() and str(link.resolve())))
            return orig_call(cmd, **kwargs)

        sup.runner = spy
        rc = sup.run()
        if rc != 0:
            return False, f"expected 0, got {rc}: {status(root)['message']}"
        if fake.bench_batches != ["before", "after", "after", "before"]:
            return False, f"ABBA order expected, got {fake.bench_batches}"
        if [c.parent.parent.name for c in fake.installs] != ["before", "after", "after", "before"]:
            return False, f"each attempt must install its own side, got {fake.installs}"
        for batch, target in seen:
            if not target or f"/{batch}/" not in target:
                return False, f"{batch} run saw only-here.md -> {target}"
        for batch, slot in mod.abba_schedule(2):
            rec = json.loads((root / "out" / f"{batch}-{slot}.json").read_text())
            sv = rec["supervisor"]
            if sv["batch"] != batch or Path(sv["checkout"]).parent.parent.name != batch or not sv["quiet"]["ok"]:
                return False, f"bad supervisor field for {batch}-{slot}: {sv}"
        env = json.loads((root / "out" / "environment.json").read_text())
        if env["claude_version"] != "2.0.0 (Claude Code)" or set(env["sides"]) != {"before", "after"}:
            return False, f"bad environment.json: {env}"
    return True, "ok"


def test_install_that_does_not_link_stops():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        fake = FakeRunner(["valid", "valid"], repo=repo, link=False)
        rc = supervisor(root, repo, sha, fake).run()
        if rc != 1 or "does not resolve" not in status(root)["message"] or fake.bench_calls:
            return False, f"expected stop before any run, got {rc} {status(root)['message']}"
    return True, "ok"


def test_install_failure_quotes_the_error_line_not_the_summary():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        fake = FakeRunner(["valid"], repo=repo)
        sup = supervisor(root, repo, sha, fake)
        (root / "out").mkdir(parents=True, exist_ok=True)
        (root / "home").mkdir(parents=True, exist_ok=True)
        sup.snapshot = {}
        stderr = ("Error: could not write the Spotlight marker in /x/worktrees (permission denied)\n"
                  "Install finished, but the Spotlight marker step failed (see the error above).\n")
        sup.runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="Claude helpers installed!\n", stderr=stderr)
        problem = sup.install_side(sup.sides["before"])
        if not problem or "permission denied" not in problem or "see the error above" in problem:
            return False, f"expected the first error line, got {problem!r}"
        sup.runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom\n")
        problem = sup.install_side(sup.sides["before"])
        if not problem or not problem.endswith("boom"):
            return False, f"without an error line the last line is quoted, got {problem!r}"
    return True, "ok"


def test_claude_version_change_stops_and_blocks_resume():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        fake = FakeRunner(["valid", "valid"], repo=repo, versions=["2.0.0", "2.0.0", "2.1.0"])
        rc = supervisor(root, repo, sha, fake).run()
        if rc != 1 or "claude version changed" not in status(root)["message"] or len(fake.bench_calls) != 1:
            return False, f"expected stop after one run, got {rc} {status(root)['message']}"
        fake2 = FakeRunner(["valid"], repo=repo, versions=["2.1.0"])
        rc = supervisor(root, repo, sha, fake2).run()
        if rc != 2 or "environment.json" not in status(root)["message"] or fake2.bench_calls:
            return False, f"resume with a new claude version must refuse, got {rc} {status(root)['message']}"
    return True, "ok"


def test_quiet_gate_waits_then_records():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        loads = [5.0, 1.0]
        sleeps = []
        fake = FakeRunner(["valid"], repo=repo)
        rc = supervisor(root, repo, sha, fake, runs=1, load_fn=lambda: loads.pop(0) if len(loads) > 1 else loads[0],
                        sleep_fn=sleeps.append).run()
        q = json.loads((root / "out" / "before-1.json").read_text())["supervisor"]["quiet"]
        if rc != 0 or len(sleeps) != 1 or not q["ok"] or q["waited_seconds"] != 30:
            return False, f"expected one wait then quiet, got rc {rc} sleeps {sleeps} quiet {q}"
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        fake = FakeRunner(["valid"], repo=repo)
        rc = supervisor(root, repo, sha, fake, runs=1, load_fn=lambda: 9.0, quiet_wait=60).run()
        q = json.loads((root / "out" / "before-1.json").read_text())["supervisor"]["quiet"]
        if rc != 0 or q["ok"] or q["waited_seconds"] != 60:
            return False, f"a never-quiet machine still runs, marked not ok; got rc {rc} quiet {q}"
    return True, "ok"


def test_heal_class_gates_retry():
    cases = (
        ("CLASS: code-under-test\nHEAL: retry patched around it", 1, "needs a human"),
        ("CLASS: model-noise\nHEAL: retry model-noise, no change", 0, None),
    )
    for reply, want_rc, want_msg in cases:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo, sha = make_repo(root)
            fake = FakeRunner(["invalid", "valid", "valid"], heal_replies=[reply], repo=repo)
            rc = supervisor(root, repo, sha, fake).run()
            st = status(root)
            if rc != want_rc or (want_msg and want_msg not in st["message"]):
                return False, f"reply {reply!r}: expected rc {want_rc}, got {rc} {st['message']}"
            if "CLASS:" not in fake.heal_prompts[0] or str(repo) not in fake.heal_prompts[0]:
                return False, "heal prompt must ask for a class and name the frozen checkouts"
    return True, "ok"


def test_refuses_a_checkout_outside_the_worktrees_layout():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo, sha = make_repo(root)
        flat = root / "flat"
        subprocess.run(["git", "clone", "-q", str(repo), str(flat)], check=True)
        fake = FakeRunner([], repo=flat)
        rc = supervisor(root, flat, sha, fake).run()
        if rc != 2 or "worktrees/ layout" not in status(root)["message"] or fake.bench_calls:
            return False, f"flat clone should refuse with 2 before any run, got {rc} {status(root)}"
        if mod.layout_problem(repo) is not None:
            return False, f"worktrees/main clone should pass: {mod.layout_problem(repo)}"
    return True, "ok"


def test_cli_rejects_mixed_modes():
    r = subprocess.run([sys.executable, str(SCRIPT), "--batch", "before", "--before-checkout", "/tmp",
                        "--after-checkout", "/", "--out", "/tmp/bench-x"], capture_output=True, text=True)
    if r.returncode != 2 or "cannot be combined" not in r.stderr:
        return False, f"expected argparse error, got {r.returncode}: {r.stderr[-300:]}"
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
            (test_refuses_a_checkout_outside_the_worktrees_layout, "refuses a checkout outside the worktrees layout"),
            (test_resume_skips_slots_with_valid_records, "resume skips valid slots"),
            (test_no_heal_retries_without_calling_claude, "--no-heal retries without claude"),
        ]),
        ("[Section 3] Interleave and hygiene", [
            (test_abba_schedule, "ABBA schedule"),
            (test_interleaved_installs_each_side_and_prunes_the_other, "interleaved installs each side and prunes the other"),
            (test_install_that_does_not_link_stops, "install that does not link stops"),
            (test_install_failure_quotes_the_error_line_not_the_summary, "install failure quotes the error line"),
            (test_claude_version_change_stops_and_blocks_resume, "claude version change stops and blocks resume"),
            (test_quiet_gate_waits_then_records, "quiet gate waits then records"),
            (test_heal_class_gates_retry, "heal class gates retry"),
            (test_cli_rejects_mixed_modes, "CLI rejects mixed modes"),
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
