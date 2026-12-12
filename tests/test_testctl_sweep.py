#!/usr/bin/env python3
"""
Tests for `python3 -m scripts.testctl sweep` (#1099). A synthetic repos root holds three fixture repos in the
`<repo>/worktrees/main` layout: a Python repo with a duplicate test, a pass-named suite and a same-shape group; a
vitest repo; and a repo with no tests. Every name is synthetic.
"""
import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
from _test_harness import Harness  # noqa: E402

from scripts.testctl import owners, sweep  # noqa: E402

h = Harness("testctl_sweep")

IDENTITY = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}
os.environ.update(IDENTITY)
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"  # no queue waits in the fixture checks

CALC = "def add(a, b):\n    return a + b\n"
SUITE = '''"""Calc tests."""
from lib.calc import add


def test_add_one():
    assert add(1, 1) == 2


def test_add_two():
    assert add(2, 2) == 4


def test_add_one_again():
    assert add(1, 1) == 2


def test_add_three():
    assert add(3, 3) == 6
'''
SPEC = '''from lib.calc import add


def test_add_is_int():
    assert isinstance(add(0, 5), int)
'''


def mgit(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), res.stderr))
    return res.stdout.strip()


def make_repo(root: Path, name: str, files: Dict[str, str], check: bool = True) -> Path:
    wt = root / name / "worktrees" / "main"
    wt.mkdir(parents=True)
    mgit(wt, "init", "-q", "-b", "main")
    for rel, text in files.items():
        (wt / rel).parent.mkdir(parents=True, exist_ok=True)
        (wt / rel).write_text(text)
    (wt / ".gitignore").write_text(".claude/\n")
    mgit(wt, "add", "-A")
    mgit(wt, "commit", "-q", "-m", "init")
    if check:
        (wt / ".claude").mkdir()
        (wt / ".claude" / "repo-cache.json").write_text(json.dumps({"commands": {"check": "python3 -c pass"}}))
    return wt


def make_root(root: Path) -> Dict[str, Path]:
    return {
        "pyrepo": make_repo(root, "pyrepo", {"lib/__init__.py": "", "lib/calc.py": CALC,
                                             "tests/test_calc.py": SUITE, "tests/test_calc_spec.py": SPEC}),
        "jsrepo": make_repo(root, "jsrepo", {"src/sum.ts": "export const sum = (a: number) => a;\n",
                                             "src/sum.test.ts": "it('sums', () => {});\n"}),
        "emptyrepo": make_repo(root, "emptyrepo", {"README.md": "nothing\n"}),
    }


def snapshot(root: Path) -> List[Tuple[str, int, int]]:
    out = []
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            p = Path(dirpath) / f
            st = p.stat()
            out.append((str(p.relative_to(root)), st.st_size, st.st_mtime_ns))
    return sorted(out)


@contextlib.contextmanager
def env(**values: str):
    old = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@contextlib.contextmanager
def recorded():
    """Wrap the sweep's command runner; yield the list of argv it ran."""
    calls: List[List[str]] = []
    inner = sweep.RUN

    def wrapper(argv, cwd, env=None, timeout=300.0):
        calls.append(list(argv))
        return inner(argv, cwd, env, timeout)

    sweep.RUN = wrapper
    try:
        yield calls
    finally:
        sweep.RUN = inner


def call_main(*args: Any, **kw: Any) -> Tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = sweep.main(*args, **kw)
    return rc, out.getvalue(), err.getvalue()


def sweep_commits(wt: Path, base: str) -> List[Tuple[str, str]]:
    shas = mgit(wt, "rev-list", "--reverse", "%s..HEAD" % base).split()
    return [(mgit(wt, "rev-parse", s + "^{tree}"), mgit(wt, "log", "-1", "--format=%B", s)) for s in shas]


def test_home_suite() -> None:
    suites = ["tests/test_a.py", "tests/test_b.py"]
    h.test_result("home suite: suffix, issue prefix, missing home",
                  [owners.home_suite(p, suites) for p in ("tests/test_a_spec_blind.py", "tests/test_1234_b.py",
                                                          "tests/test_c_spec.py")]
                  == ["tests/test_a.py", "tests/test_b.py", None])


def test_scan_reports_all_and_writes_nothing() -> None:
    base = Path(temp_dir("sweep-scan-"))
    repos = make_root(base / "repos")
    home = base / "sweeps"
    before = snapshot(base)
    with env(CLAUDE_REPOS_ROOT=str(base / "repos"), TESTCTL_SWEEP_HOME=str(home)), recorded() as calls:
        rc, out, _err = call_main("scan", None, True, None, as_json=True)
    rows = {r["repo"]: r for r in json.loads(out)}
    h.test_result("scan: all three repos reported", rc == 0 and set(rows) == {"pyrepo", "jsrepo", "emptyrepo"}, out)
    py = rows.get("pyrepo", {})
    h.test_result("scan: python repo counts the dup, the shape group and the pass-named file",
                  (py.get("status"), py.get("units"), py.get("dup_units"), py.get("shape_groups"), py.get("misplaced"))
                  == ("ready", 5, 1, 1, 1), py)
    h.test_result("scan: vitest repo counted, adapter flagged as not yet",
                  rows.get("jsrepo", {}).get("lang") == "vitest" and "not yet" in rows["jsrepo"].get("note", ""),
                  rows.get("jsrepo"))
    h.test_result("scan: repo with no tests skipped with its reason",
                  (rows.get("emptyrepo", {}).get("status"), rows.get("emptyrepo", {}).get("reason"))
                  == ("skipped", "no tests"), rows.get("emptyrepo"))
    h.test_result("scan: no file under the root changed and no state written",
                  snapshot(base) == before and not home.exists())
    h.test_result("scan: no push", not any("push" in c for c in calls))
    with env(CLAUDE_REPOS_ROOT=str(base / "repos"), TESTCTL_SWEEP_HOME=str(home)):
        rc, out, _err = call_main("scan", None, True, None)
    h.test_result("scan: plain table has a header and the skip reason",
                  rc == 0 and out.startswith("repo") and "emptyrepo: skipped, no tests" in out, out)
    mgit(repos["pyrepo"], "commit", "-q", "--allow-empty", "-m", "noop")
    (repos["pyrepo"] / "lib" / "calc.py").write_text(CALC + "# edit\n")
    with env(CLAUDE_REPOS_ROOT=str(base / "repos")):
        rc, out, _err = call_main("scan", None, True, None, as_json=True)
    dirty = {r["repo"]: r for r in json.loads(out)}["pyrepo"]
    h.test_result("scan: dirty default worktree skipped", dirty.get("reason") == "dirty default worktree", dirty)
    shutil.rmtree(str(base), ignore_errors=True)


def test_nested_python_tests_skipped() -> None:
    base = Path(temp_dir("sweep-nested-"))
    wt = make_repo(base / "repos", "nested", {"tools/x/tests/test_a.py": "def test_a():\n    assert 1\n"})
    repo = sweep.classify_repo(sweep.Repo("nested", wt, "main"))
    h.test_result("classify: python tests outside a top-level tests/ are skipped with that reason",
                  (repo.lang, repo.status) == ("python", "skipped") and "outside a top-level tests/" in repo.reason,
                  repo.reason)
    shutil.rmtree(str(base), ignore_errors=True)


def test_full_level_not_yet() -> None:
    rc, _out, err = call_main("full", ".", False, None)
    h.test_result("full: exits 2 with a not-yet message", rc == 2 and "not built yet" in err, err)


def run_mechanical(repo: Path, home: Path) -> Tuple[int, str, str]:
    with env(TESTCTL_SWEEP_HOME=str(home)):
        return call_main("mechanical", str(repo), False, None, queue=False)


def test_mechanical() -> None:
    base = Path(temp_dir("sweep-mech-"))
    repos = make_root(base / "repos")
    py = repos["pyrepo"]
    home = base / "sweeps"
    base_sha = mgit(py, "rev-parse", "HEAD")
    with recorded() as calls:
        rc, out, err = run_mechanical(py, home)
    h.test_result("mechanical: exit 0", rc == 0, out + err)
    states = list(home.glob("*/state.json"))
    state = json.loads(states[0].read_text()) if states else {}
    wt = Path(state.get("worktree", "/nonexistent"))
    h.test_result("mechanical: new worktree on chore/test-tidy-<date> beside the default one",
                  state.get("branch", "").startswith("chore/test-tidy-") and wt.parent.resolve() == py.parent.resolve()
                  and mgit(wt, "branch", "--show-current") == state.get("branch"), state)
    commits = sweep_commits(wt, base_sha) if wt.is_dir() else []
    msgs = [m for _t, m in commits]
    h.test_result("mechanical: one commit per batch, each with its trailer",
                  len(commits) == 3 and all("Testctl-Sweep: %s batch %d" % (state["id"], i + 1) in m
                                            for i, m in enumerate(msgs)), msgs)
    h.test_result("mechanical: the dup is deleted with its survivor named",
                  bool(msgs) and "delete tests/test_calc.py::test_add_one_again (survivor: tests/test_calc.py::"
                  "test_add_one)" in msgs[0], msgs[:1])
    suite = (wt / "tests" / "test_calc.py").read_text() if wt.is_dir() else ""
    h.test_result("mechanical: the _spec suite moved home",
                  not (wt / "tests" / "test_calc_spec.py").exists() and "def test_add_is_int" in suite
                  and suite.count("from lib.calc import add") == 1, suite)
    h.test_result("mechanical: the same-shape group folded into one table after the break-it check",
                  "_CASES = [" in suite and "def test_add_one" not in suite.replace("'test_add_one'", ""), suite)
    run_folded = subprocess.run([sys.executable, "-c", sweep._DRIVER, str(wt / "tests"),
                                 str(wt / "tests" / "test_calc.py")], cwd=str(wt), capture_output=True, text=True)
    h.test_result("mechanical: the tidied suite still passes", run_folded.returncode == 0, run_folded.stderr)
    h.test_result("mechanical: the full check ran and passed", (state.get("check") or {}).get("result") == "pass",
                  state.get("check"))
    h.test_result("mechanical: push commands printed, never run",
                  "push -u origin %s" % state.get("branch") in out
                  and not any("push" in c for c in calls) and not any(Path(c[0]).name == "gh" for c in calls))
    h.test_result("mechanical: the default worktree is untouched", mgit(py, "rev-parse", "HEAD") == base_sha
                  and not mgit(py, "status", "--porcelain", "--untracked-files=no"))
    head = mgit(wt, "rev-parse", "HEAD") if wt.is_dir() else ""
    rc2, out2, err2 = run_mechanical(py, home)
    h.test_result("mechanical: a second run is a no-op", rc2 == 0 and mgit(wt, "rev-parse", "HEAD") == head
                  and "this run changed nothing" in out2 and len(list(home.glob("*/state.json"))) == 1, out2 + err2)
    (wt / "tests" / "test_calc.py").write_text(suite + "\n# a human edit\n")
    mgit(wt, "commit", "-q", "-am", "human")
    rc3, _out3, err3 = run_mechanical(py, home)
    h.test_result("mechanical: a HEAD the sweep did not record stops for a human",
                  rc3 == 1 and "stopped for a human" in err3, err3)
    shutil.rmtree(str(base), ignore_errors=True)


def test_red_check_reverts_the_batch() -> None:
    base = Path(temp_dir("sweep-red-"))
    suite = "def test_one():\n    assert 1 + 1 == 2\n"
    spec = "def test_own_file():\n    assert __file__.endswith('_spec.py')\n"
    py = make_repo(base / "repos", "pyrepo", {"tests/test_calc.py": suite, "tests/test_calc_spec.py": spec},
                   check=False)
    check = ("python3 -c \"import runpy; g = runpy.run_path('tests/test_calc.py'); "
             "[f() for n, f in g.items() if n.startswith('test_')]\"")
    (py / ".claude").mkdir()
    (py / ".claude" / "repo-cache.json").write_text(json.dumps({"commands": {"check": check}}))
    home = base / "sweeps"
    rc, out, err = run_mechanical(py, home)
    state = json.loads(next(home.glob("*/state.json")).read_text())
    wt = Path(state["worktree"])
    h.test_result("red check: the move batch that turned the suite red is reverted, and the re-check passes",
                  rc == 0 and state.get("reverted") == [2] and (state.get("check") or {}).get("result") == "pass"
                  and (wt / "tests" / "test_calc_spec.py").exists()
                  and mgit(wt, "log", "-1", "--format=%s").startswith("Revert"), out + err)
    shutil.rmtree(str(base), ignore_errors=True)


class Killed(Exception):
    pass


def test_kill_and_resume() -> None:
    results = []
    for kill in (False, True):
        base = Path(temp_dir("sweep-kill-"))
        py = make_root(base / "repos")["pyrepo"]
        home = base / "sweeps"
        base_sha = mgit(py, "rev-parse", "HEAD")
        rc_killed = None
        if kill:
            def hook(stage: str, n: int) -> None:
                if n == 2:
                    raise Killed()
            sweep.HOOK = hook
            try:
                run_mechanical(py, home)
            except Killed:
                rc_killed = "killed"
            finally:
                sweep.HOOK = None
            state = json.loads(next(home.glob("*/state.json")).read_text())
            running = [b["n"] for b in state["batches"] if b["status"] == "running"]
            h.test_result("kill: the state shows batch 2 running", rc_killed == "killed" and running == [2], state)
        rc, out, err = run_mechanical(py, home)
        state = json.loads(next(home.glob("*/state.json")).read_text())
        results.append((rc, sweep_commits(Path(state["worktree"]), base_sha)))
        shutil.rmtree(str(base), ignore_errors=True)
    h.test_result("kill: the resumed run ends with the same commits as an uninterrupted one",
                  results[0][0] == results[1][0] == 0 and results[0][1] == results[1][1] and len(results[0][1]) == 3,
                  results)


def test_fold_skipped_without_a_break() -> None:
    base = Path(temp_dir("sweep-nobreak-"))
    suite = "\n\n".join("def test_len_%d():\n    assert len('%s') == %d\n" % (i, "x" * i, i) for i in (1, 2, 3))
    py = make_repo(base / "repos", "pyrepo", {"tests/test_len.py": suite})
    home = base / "sweeps"
    rc, out, err = run_mechanical(py, home)
    h.test_result("fold: no break in repo code means no fold, and the reason is reported",
                  rc == 0 and "no break found" in out and "nothing to push" in out, out + err)
    shutil.rmtree(str(base), ignore_errors=True)


def test_plan_move_refuses_script_style() -> None:
    owner = "def check():\n    assert True\n\nif __name__ == '__main__':\n    check()\n"
    text, why = sweep.plan_move("tests/test_a_spec.py", "def test_x():\n    assert 1\n", "tests/test_a.py", owner)
    h.test_result("move: a script-style owner is left for a hand move", text is None and "by hand" in why, why)


def test_dups_keep_referenced_units() -> None:
    text = ("def test_a():\n    assert 1 == 1\n\n\ndef test_b():\n    assert 1 == 1\n\n\n"
            "CASES = [test_b]\n")
    new, actions, skipped = sweep.plan_dups("tests/test_x.py", text, {}, 10)
    h.test_result("dups: a duplicate referenced by name is kept", new == text and not actions and skipped, skipped)


def test_cross_file_dups_are_counted_not_deleted() -> None:
    texts = {"tests/test_%s.py" % n: "def test_%s():\n    assert 2 * 3 == 6\n" % n for n in ("a", "b")}
    edits = [sweep.plan_dups(p, t, texts, 10)[1] for p, t in texts.items()]
    h.test_result("dups: a duplicate in another file is counted for the report and neither file is edited",
                  sweep._cross_file_dups(texts) == 1 and edits == [[], []], edits)


test_home_suite()
test_scan_reports_all_and_writes_nothing()
test_nested_python_tests_skipped()
test_full_level_not_yet()
test_mechanical()
test_kill_and_resume()
test_red_check_reverts_the_batch()
test_fold_skipped_without_a_break()
test_plan_move_refuses_script_style()
test_dups_keep_referenced_units()
test_cross_file_dups_are_counted_not_deleted()
h.summarize_and_exit()
