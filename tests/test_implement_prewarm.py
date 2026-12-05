#!/usr/bin/env python3
"""
Test suite for scripts/implement-prewarm.py (compute / resolve of the pre-warmed Round sizing).

Covers SHA-match reuse, SHA mismatch recompute, invalid-file recompute, key-field misses,
compute/resolve parity, ledger-free side effects, atomic writes and payload content.

Run with: python3 tests/test_implement_prewarm.py
"""

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

from _test_harness import REPO_ROOT, Harness

SCRIPT = REPO_ROOT / "scripts" / "implement-prewarm.py"

h = Harness("IMPLEMENT PREWARM TEST SUITE")

TESTS_HEADING = "### Tests (written spec-blind in Round 2)"
PLAN_NO_TESTS = "# Plan\n\n## Implementation Steps\n\n### Step 1\nFiles: `src/app.py`\n"
PLAN_WITH_TESTS = (
    "# Plan\n\n## Implementation Steps\n\n### Step 1\nFiles: `src/app.py`\n\n"
    f"{TESTS_HEADING}\n\n- app returns 2\n\nTargets: `src/app.py`\n"
)


def load_module():
    spec = importlib.util.spec_from_file_location("implement_prewarm_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(repo, *args):
    result = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
         *args],
        cwd=repo, capture_output=True, text=True, check=True)
    return result.stdout.strip()


class Env:
    """A temp git repo with three commits, a scratch dir, a plan and a units file."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo = root / "repo"
        self.scratch = root / "scratch"
        self.repo.mkdir()
        self.scratch.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "src").mkdir()
        (self.repo / "tests").mkdir()
        (self.repo / "src" / "app.py").write_text("X = 0\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "c0")
        self.c0 = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "src" / "app.py").write_text("X = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "c1")
        self.c1 = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "src" / "app.py").write_text("X = 2\n")
        (self.repo / "tests" / "test_app.py").write_text("print('t')\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "c2")
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.plan = root / "plan.md"
        self.plan.write_text(PLAN_NO_TESTS)
        self.units = root / "units.json"
        self.units.write_text('{"units": []}\n')
        self.run_key = "run-1"
        self.start = self.c0

    def cleanup(self):
        self.tmp.cleanup()

    @property
    def prewarm(self):
        return self.scratch / "prewarm.json"

    def cli(self, mode, key_sha=None, post_gate=None, start=None, run_key=None, units=True):
        cmd = [sys.executable, str(SCRIPT), mode,
               "--repo", str(self.repo), "--scratch", str(self.scratch),
               "--run-key", run_key or self.run_key,
               "--start-sha", start or self.start,
               "--plan", str(self.plan)]
        if units:
            cmd += ["--units-json", str(self.units)]
        if mode == "compute":
            cmd += ["--key-sha", key_sha or self.head]
        else:
            cmd += ["--post-gate-sha", post_gate or self.head]
        return subprocess.run(cmd, capture_output=True, text=True)

    def compute(self, **kw):
        r = self.cli("compute", **kw)
        assert r.returncode == 0, r.stderr
        return json.loads(self.prewarm.read_text())

    def resolve_py(self, mod, post_gate=None, start=None, run_key=None, units=True):
        return mod.resolve(self.repo, self.scratch, run_key or self.run_key, start or self.start,
                           self.plan, self.units if units else None, post_gate or self.head)

    def files(self):
        return {p.name for p in self.scratch.iterdir()}


SENTINEL = {
    "round_sizing": {"changed_paths": ["__sentinel__"], "test_paths": ["__sentinel__"],
                     "non_test_paths": ["__sentinel__"], "round2_tests_required": True,
                     "forced_class": "full"},
    "planned_paths": ["__sentinel__"],
}


def seed_sentinel(env, data, key_sha=None):
    data = dict(data)
    data["payload"] = SENTINEL
    if key_sha is not None:
        data["key_sha"] = key_sha
    env.prewarm.write_text(json.dumps(data))


class Counting:
    def __init__(self):
        self.calls = []

    def __call__(self, repo, start_sha, key_sha, plan_path):
        self.calls.append((start_sha, key_sha))
        return {"round_sizing": {"changed_paths": ["recomputed"], "test_paths": [],
                                 "non_test_paths": ["recomputed"], "round2_tests_required": False,
                                 "forced_class": None},
                "planned_paths": None}


def flip_last(sha):
    return sha[:-1] + ("0" if sha[-1] != "0" else "1")


def run_case(name, fn):
    env = Env()
    try:
        fn(env)
        h.test_result(name, True)
    except BaseException:
        h.test_result(name, False, traceback.format_exc(limit=3).strip().splitlines()[-1])
    finally:
        env.cleanup()


# T1
def t1(env):
    mod = load_module()
    data = env.compute()
    seed_sentinel(env, data)
    stub = Counting()
    mod.compute_payload = stub
    outcome, payload = env.resolve_py(mod)
    assert outcome == "hit", outcome
    assert payload["round_sizing"]["changed_paths"] == ["__sentinel__"], payload
    assert payload["planned_paths"] == ["__sentinel__"]
    assert stub.calls == []


# T2
def t2(env):
    mod = load_module()
    data = env.compute()
    seed_sentinel(env, data, key_sha=flip_last(env.head))
    stub = Counting()
    mod.compute_payload = stub
    outcome, payload = env.resolve_py(mod)
    assert outcome == "miss-sha", outcome
    assert "__sentinel__" not in json.dumps(payload)
    assert len(stub.calls) == 1 and stub.calls[0][1] == env.head, stub.calls
    # CLI path with the real compute
    seed_sentinel(env, data, key_sha=flip_last(env.head))
    r = env.cli("resolve")
    assert r.returncode == 0, r.stderr
    assert r.stderr.splitlines()[0] == "PREWARM: miss-sha", r.stderr
    assert "__sentinel__" not in r.stdout


# T3
def t3(env):
    base = env.compute()
    cases = {}
    cases["miss-absent"] = None
    cases["trunc"] = '{"schema_version": 1, "run_'
    cases["nondict"] = "[1, 2]"
    cases["schema2"] = json.dumps({**base, "schema_version": 2})
    nokey = dict(base)
    del nokey["key_sha"]
    cases["nokey"] = json.dumps(nokey)
    cases["short"] = json.dumps({**base, "key_sha": env.head[:7]})

    def mutate(edit):
        doc = json.loads(json.dumps(base))
        edit(doc)
        return json.dumps(doc)

    shape_edits = {
        "changed-not-list": lambda d: d["payload"]["round_sizing"].update(changed_paths="src/app.py"),
        "changed-non-str-item": lambda d: d["payload"]["round_sizing"].update(changed_paths=[1]),
        "test-not-list": lambda d: d["payload"]["round_sizing"].update(test_paths=None),
        "nontest-not-list": lambda d: d["payload"]["round_sizing"].update(non_test_paths=[1]),
        "round2-not-bool": lambda d: d["payload"]["round_sizing"].update(round2_tests_required="yes"),
        "round2-int": lambda d: d["payload"]["round_sizing"].update(round2_tests_required=0),
        "forced-partial": lambda d: d["payload"]["round_sizing"].update(forced_class="partial"),
        "forced-missing": lambda d: d["payload"]["round_sizing"].pop("forced_class"),
        "sizing-not-dict": lambda d: d["payload"].update(round_sizing=[]),
        "no-round-sizing": lambda d: d["payload"].pop("round_sizing"),
        "no-planned-paths": lambda d: d["payload"].pop("planned_paths"),
        "planned-not-list": lambda d: d["payload"].update(planned_paths="src/app.py"),
        "run-key-not-str": lambda d: d.update(run_key=5),
        "start-sha-not-str": lambda d: d.update(start_sha=None),
        "plan-hash-not-str": lambda d: d.update(plan_sha256=["x"]),
        "units-hash-not-str": lambda d: d.update(units_sha256=7),
    }
    for label, edit in shape_edits.items():
        cases[label] = mutate(edit)
    for label, content in cases.items():
        expected = "miss-absent" if content is None else "miss-invalid"
        if content is None:
            env.prewarm.unlink()
        else:
            env.prewarm.write_text(content)
        (env.scratch / "prewarm-outcome.txt").unlink(missing_ok=True)
        r = env.cli("resolve")
        assert r.returncode == 0, (label, r.stderr)
        assert r.stderr.splitlines()[0] == f"PREWARM: {expected}", (label, r.stderr)
        payload = json.loads(r.stdout)
        assert payload == base["payload"], label


# T4
def t4(env):
    mod = load_module()
    base = env.compute()

    def check(label, **kw):
        stub = Counting()
        mod.compute_payload = stub
        outcome, _ = env.resolve_py(mod, **kw)
        assert outcome == "miss-key", (label, outcome)
        assert len(stub.calls) == 1, label

    env.plan.write_text(PLAN_NO_TESTS + "\nextra line\n")
    check("plan")
    env.plan.write_text(PLAN_NO_TESTS)
    check("run_key", run_key="run-2")
    check("start_sha", start=env.c1)
    env.units.write_text('{"units": [{"id": 1}]}\n')
    check("units")
    env.units.write_text('{"units": []}\n')
    stub = Counting()
    mod.compute_payload = stub
    assert env.resolve_py(mod)[0] == "hit"
    assert base["key_sha"] == env.head


# T5
def t5(env):
    mod = load_module()
    data = env.compute()
    env.prewarm.unlink()
    outcome, payload = env.resolve_py(mod)
    assert outcome == "miss-absent", outcome
    assert payload == data["payload"]


# T6
def t6(env):
    ledger = env.scratch / "ledger.md"
    ledger.write_bytes(b"| 1 | a | done |\n| 2 | b | done |\n")
    before_bytes = ledger.read_bytes()
    before = env.files()
    env.compute()
    assert ledger.read_bytes() == before_bytes
    assert env.files() - before == {"prewarm.json"}, env.files()
    before = env.files()
    r = env.cli("resolve")
    assert r.returncode == 0, r.stderr
    assert env.files() - before == {"prewarm-outcome.txt"}, env.files()
    assert env.files() == {"ledger.md", "prewarm.json", "prewarm-outcome.txt"}
    assert (env.scratch / "prewarm-outcome.txt").read_text().strip() == "PREWARM: hit"
    env.prewarm.unlink()
    (env.scratch / "prewarm-outcome.txt").unlink()
    before = env.files()
    r = env.cli("resolve")
    assert r.returncode == 0, r.stderr
    assert env.files() - before == {"prewarm-outcome.txt"}, env.files()
    assert ledger.read_bytes() == before_bytes
    assert "implement-ledger" not in SCRIPT.read_text()


# T7
def t7(env):
    wrapper = (
        "import os, runpy, sys\n"
        "def boom(*a, **k):\n    raise OSError('boom')\n"
        "os.replace = boom\n"
        "sys.argv = sys.argv[1:]\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    cmd = [sys.executable, "-c", wrapper, str(SCRIPT), "compute",
           "--repo", str(env.repo), "--scratch", str(env.scratch), "--run-key", env.run_key,
           "--start-sha", env.start, "--plan", str(env.plan), "--key-sha", env.head]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "PREWARM-COMPUTE: failed" in r.stderr, r.stderr
    assert env.files() == set(), env.files()


# T8
def t8_tests_section(env):
    env.plan.write_text(PLAN_WITH_TESTS)
    data = env.compute()
    sizing = data["payload"]["round_sizing"]
    assert sizing["forced_class"] == "full"
    assert sizing["round2_tests_required"] is True


def t8_empty_diff(env):
    env.plan.write_text(PLAN_WITH_TESTS)
    data = env.compute(start=env.head)
    assert data["payload"]["round_sizing"]["changed_paths"] == []
    assert data["payload"]["round_sizing"]["forced_class"] == "full"
    assert data["payload"]["planned_paths"] == ["src/app.py"]


def t8_split_paths(env):
    sizing = env.compute()["payload"]["round_sizing"]
    assert sorted(sizing["changed_paths"]) == ["src/app.py", "tests/test_app.py"]
    assert sizing["test_paths"] == ["tests/test_app.py"]
    assert sizing["non_test_paths"] == ["src/app.py"]
    assert sizing["round2_tests_required"] is False


def t8_uncommitted(env):
    clean = env.compute()["payload"]
    (env.repo / "src" / "app.py").write_text("X = 99\n")
    (env.repo / "tests" / "test_new.py").write_text("print('new')\n")
    (env.repo / "src" / "untracked.py").write_text("Y = 1\n")
    dirty = env.compute()["payload"]
    assert dirty == clean


# T9: resolve exits 2 on an invalid --start-sha and prints nothing to stdout
def t9_bad_start_sha(env):
    r = env.cli("resolve", start="abc123")
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert r.stdout == "", r.stdout
    assert "invalid --start-sha" in r.stderr, r.stderr


# T10: a failed outcome-file write exits 2 with empty stdout
def t10_outcome_write_fails(env):
    mod = load_module()

    def boom(scratch, line):
        raise OSError("disk full")

    mod._write_outcome = boom
    argv = ["implement-prewarm.py", "resolve",
            "--repo", str(env.repo), "--scratch", str(env.scratch),
            "--run-key", env.run_key, "--start-sha", env.start,
            "--plan", str(env.plan), "--units-json", str(env.units),
            "--post-gate-sha", env.head]
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = mod.main(argv)
    assert rc == 2, (rc, err.getvalue())
    assert out.getvalue() == "", out.getvalue()
    assert "failed to write outcome file" in err.getvalue(), err.getvalue()


# T11: compute_payload rejects a start_sha that is not a full 40-hex SHA
def t11_compute_payload_rejects_short_start(env):
    mod = load_module()
    try:
        mod.compute_payload(env.repo, env.head[:7], env.head, env.plan)
    except ValueError as e:
        assert "40-hex" in str(e), str(e)
    else:
        raise AssertionError("compute_payload accepted a short start_sha")


# T12: awkward filenames (space, newline, quote) survive the -z diff parsing intact
def t12_awkward_filenames(env):
    before = env.head
    names = ["src/sp ace.py", "src/nl\nline.py", 'src/q"uote.py']
    for name in names:
        (env.repo / name).write_text("Z = 1\n")
    git(env.repo, "add", "-A")
    git(env.repo, "commit", "-q", "-m", "awkward")
    after = git(env.repo, "rev-parse", "HEAD")
    sizing = env.compute(start=before, key_sha=after)["payload"]["round_sizing"]
    assert sizing["changed_paths"] == sorted(names), sizing["changed_paths"]
    assert sizing["non_test_paths"] == sorted(names), sizing["non_test_paths"]


run_case("T1 SHA match reuses the stored payload", t1)
run_case("T2 SHA mismatch recomputes without error", t2)
run_case("T3 absent/invalid files recompute and exit 0", t3)
run_case("T4 key fields each cause miss-key", t4)
run_case("T5 recomputed payload equals computed payload", t5)
run_case("T6 only expected files written; ledger untouched", t6)
run_case("T7 failed atomic write leaves nothing behind", t7)
run_case("T8 Tests section forces class full", t8_tests_section)
run_case("T8 empty diff forces full and uses Targets", t8_empty_diff)
run_case("T8 changed files split into test and non-test", t8_split_paths)
run_case("T8 uncommitted edits do not affect payload", t8_uncommitted)
run_case("T9 resolve exits 2 on invalid --start-sha with empty stdout", t9_bad_start_sha)
run_case("T10 failed outcome write exits 2 with empty stdout", t10_outcome_write_fails)
run_case("T11 compute_payload rejects non-full start_sha", t11_compute_payload_rejects_short_start)
run_case("T12 awkward filenames stay intact in changed_paths", t12_awkward_filenames)

h.summarize_and_exit()
