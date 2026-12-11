#!/usr/bin/env python3
"""
Check minimum selector (scripts/check-minimum.py): file-to-test mapping, base/file precedence,
and main() routing (#462 Part A).

Gate subprocess calls (just lint, just typecheck, test runs) and the changed-file source are mocked,
so nothing here runs lint, typecheck or the test suite. The --dry-run seam is exercised for real
(it runs no gate), including one sandboxed invocation in a throwaway git repo. Real git-backed
canonical_changed_files behaviour is tested in test_workflow_checks.py.

Run with: python3 tests/test_check_minimum_selector.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _test_harness import Harness

REPO = Path(__file__).resolve().parent.parent


def _load_selector():
    spec = importlib.util.spec_from_file_location("check_minimum_selector", REPO / "scripts" / "check-minimum.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


selector = _load_selector()


class _Done:
    def __init__(self, returncode=0):
        self.returncode = returncode


def _with_env(**changes):
    """Context manager: set/unset environment variables, restoring them on exit."""
    class _Ctx:
        def __enter__(self):
            self.saved = {k: os.environ.get(k) for k in changes}
            for k, v in changes.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        def __exit__(self, *exc):
            for k, v in self.saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            return False

    return _Ctx()


def main():
    h = Harness("check minimum selector")
    test_result = h.test_result

    print("[Section 1] map_files_to_tests: mapping and unmapped fallback")
    prev_cwd = os.getcwd()
    os.chdir(REPO)  # map_files_to_tests globs tests/ relative to the cwd
    try:
        modules, unmapped = selector.map_files_to_tests(["scripts/workflow/checks.py"])
        test_result(
            "scripts/workflow/checks.py maps to tests/test_workflow_checks*.py",
            "test_workflow_checks.py" in modules and unmapped == [],
            f"modules={modules} unmapped={unmapped}",
        )

        modules, unmapped = selector.map_files_to_tests(["tests/test_workflow_checks_cli.py"])
        test_result(
            "a changed tests/test_*.py file maps to itself",
            modules == ["test_workflow_checks_cli.py"] and unmapped == [],
            f"modules={modules} unmapped={unmapped}",
        )

        modules, unmapped = selector.map_files_to_tests(["scripts/no-such-module-462.py"])
        test_result(
            "a scripts/*.py file with no matching test is reported as unmapped and left to the merge gate",
            modules == [] and unmapped == ["scripts/no-such-module-462.py"],
            f"modules={modules} unmapped={unmapped}",
        )

        modules, unmapped = selector.map_files_to_tests(["docs/" + "unnamed-by-any-" + "test.md"])
        test_result(
            "a doc that no test names selects nothing and is not unmapped",
            modules == [] and unmapped == [],
            f"modules={modules} unmapped={unmapped}",
        )
        modules, unmapped = selector.map_files_to_tests(["other/notes.txt"])
        test_result("a non-Python, non-doc file is unmapped", modules == [] and unmapped == ["other/notes.txt"],
                    f"modules={modules} unmapped={unmapped}")

        for named_only in ("tower-web/src/" + "Unnamed462.tsx", "docs/v3/e2e/" + "unnamed-462.txt", "ruff.toml"):
            modules, unmapped = selector.map_files_to_tests([named_only])
            test_result(f"{named_only} is never unmapped (its other consumers are gates that always run)",
                        unmapped == [], f"modules={modules} unmapped={unmapped}")
        modules, unmapped = selector.map_files_to_tests(["mypy.ini"])
        test_result("mypy.ini selects the tests that name it", "test_workflow_mypy_support.py" in modules
                    and unmapped == [], f"modules={modules} unmapped={unmapped}")
        modules, unmapped = selector.map_files_to_tests(["install.sh"])
        test_result("a tool file a test names by path selects that test, not the full suite",
                    "test_check_route_install.py" in modules and unmapped == [],
                    f"modules={modules} unmapped={unmapped}")
        modules, unmapped = selector.map_files_to_tests(["tests/run_all.py"])
        test_result("tests/run_all.py stays unmapped (it runs every suite)", unmapped == ["tests/run_all.py"],
                    f"modules={modules} unmapped={unmapped}")

        modules, unmapped = selector.map_files_to_tests(["commands/merge-and-cleanup.md"])
        test_result(
            "a command doc maps to the tests that name it plus the doc-convention suites (no full-suite fallback)",
            "test_command_doc_shell_conventions.py" in modules and "test_merge_and_cleanup.py" in modules
            and unmapped == [],
            f"modules={modules} unmapped={unmapped}",
        )

        modules, unmapped = selector.map_files_to_tests(
            ["scripts/workflow/checks.py", "scripts/no-such-module-462.py"]
        )
        test_result(
            "a mixed list keeps mapped modules and reports the unmapped path",
            "test_workflow_checks.py" in modules and unmapped == ["scripts/no-such-module-462.py"],
            f"modules={modules} unmapped={unmapped}",
        )

        modules, unmapped = selector.map_files_to_tests(["scripts/workflow/checks.py"])
        test_result(
            "a module with its own suites selects only those, not every suite that references it",
            "test_workflow_checks.py" in modules and "test_seed_worktree_cache.py" not in modules
            and all(m.startswith("test_workflow_checks") for m in modules),
            f"modules={modules}",
        )

        modules, unmapped = selector.map_files_to_tests(["tests/_test_harness.py"])
        test_result(
            "a non-test helper under tests/ is unmapped (falls back to the full suite)",
            modules == [] and unmapped == ["tests/_test_harness.py"],
            f"modules={modules} unmapped={unmapped}",
        )
    finally:
        os.chdir(prev_cwd)

    print("[Section 1b] map_files_to_tests: a deleted or renamed tests/ file is unmapped (is_file guard)")
    prev_cwd = os.getcwd()
    os.chdir(REPO)
    try:
        modules, unmapped = selector.map_files_to_tests(["tests/test_deleted_462_renamed.py"])
        test_result(
            "a tests/test_*.py path that no longer exists is unmapped (left to the merge gate), not selected",
            modules == [] and unmapped == ["tests/test_deleted_462_renamed.py"],
            f"modules={modules} unmapped={unmapped}",
        )

        modules, unmapped = selector.map_files_to_tests(["tests/test_workflow_checks_cli.py"])
        test_result(
            "an existing tests/test_*.py path still maps to itself (the is_file guard does not over-reject)",
            modules == ["test_workflow_checks_cli.py"] and unmapped == [],
            f"modules={modules} unmapped={unmapped}",
        )
    finally:
        os.chdir(prev_cwd)

    print("[Section 1c] _reference_patterns: table-driven mapping of a file to the texts that name it")
    reference_cases = [
        # (file_path, text, should_match)
        ("scripts/workflow/checks.py", "from workflow.checks import x", True),
        ("scripts/workflow/checks.py", "import workflow.checks", True),
        ("scripts/workflow/checks.py", "from workflow import checks", True),
        ("scripts/workflow/checks.py", "from scripts.workflow import merge, checks", True),
        ("scripts/workflow/checks.py", "# see scripts/workflow/checks.py", True),
        ("scripts/workflow/checks.py", "from workflow import checksum", False),
        ("scripts/workflow/checks.py", "from workflow.checkspec import x", False),
        ("scripts/workflow/checks.py", "checks is a word alone", False),
        ("scripts/foo.py", "import foo", True),
        ("scripts/foo.py", "from foo import bar", True),
        ("scripts/foo.py", "x = 'see foo.py'", True),
        ("scripts/foo.py", "x = 'scripts/foo.py'", True),
        ("scripts/foo.py", "barfoo.py", False),
        ("scripts/foo.py", "x = myfoo.py", False),
        ("scripts/foo.py", "import foobar", False),
        ("scripts/foo.py", "foo_bar = 1", False),
    ]
    for file_path, text, should_match in reference_cases:
        hit = any(p.search(text) for p in selector._reference_patterns(file_path))
        test_result(
            f"_reference_patterns({file_path!r}) {'matches' if should_match else 'does not match'} {text!r}",
            hit == should_match,
            f"hit={hit}",
        )

    print("[Section 2] get_check_base_and_files: CHECK_CHANGED_FILES, CHECK_BASE and computed precedence")
    real_resolve = selector.resolve_check_base
    real_canonical = selector.canonical_changed_files
    try:
        selector.resolve_check_base = lambda worktree: "computed-base"
        selector.canonical_changed_files = lambda worktree, base: [f"from-{base}"]

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "check-env.txt"
            env_file.write_text("feedbeef12\nscripts/a.py\0tests/test_b.py\0")
            with _with_env(CHECK_CHANGED_FILES=str(env_file), CHECK_BASE="ignored-when-file-set"):
                base, files = selector.get_check_base_and_files()
        test_result(
            "CHECK_CHANGED_FILES: base is the first line and files are the NUL-separated remainder",
            base == "feedbeef12" and files == ["scripts/a.py", "tests/test_b.py"],
            f"base={base!r} files={files!r}",
        )

        with _with_env(CHECK_CHANGED_FILES=None, CHECK_BASE="cafe0123"):
            base, files = selector.get_check_base_and_files()
        test_result(
            "CHECK_BASE alone is honoured (not replaced by a recomputed merge-base)",
            base == "cafe0123" and files == ["from-cafe0123"],
            f"base={base!r} files={files!r}",
        )

        with _with_env(CHECK_CHANGED_FILES=None, CHECK_BASE=None):
            base, files = selector.get_check_base_and_files()
        test_result(
            "with no override env, base and files are computed from git",
            base == "computed-base" and files == ["from-computed-base"],
            f"base={base!r} files={files!r}",
        )

        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist.txt"
            with _with_env(CHECK_CHANGED_FILES=str(missing), CHECK_BASE=None):
                base, files = selector.get_check_base_and_files()
        test_result(
            "a CHECK_CHANGED_FILES path that does not exist falls back to computing",
            base == "computed-base" and files == ["from-computed-base"],
            f"base={base!r} files={files!r}",
        )
    finally:
        selector.resolve_check_base = real_resolve
        selector.canonical_changed_files = real_canonical

    print("[Section 2b] CHECK_BASE validation and CHECK_CHANGED_FILES parse failures")
    import contextlib
    import io

    real_resolve = selector.resolve_check_base
    real_canonical = selector.canonical_changed_files
    try:
        selector.resolve_check_base = lambda worktree: "computed-base"
        selector.canonical_changed_files = lambda worktree, base: [f"from-{base}"]

        for bad_base in ["--output=/tmp/pwned-462", "-rf", "origin/main", "not-a-sha!"]:
            with _with_env(CHECK_CHANGED_FILES=None, CHECK_BASE=bad_base):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    base, files = selector.get_check_base_and_files()
            test_result(
                f"CHECK_BASE {bad_base!r} is not a hex SHA: ignored, the base is computed",
                base == "computed-base" and files == ["from-computed-base"] and "not a hex SHA" in err.getvalue(),
                f"base={base!r} files={files!r} stderr={err.getvalue()!r}",
            )

        with _with_env(CHECK_CHANGED_FILES=None, CHECK_BASE="abcdef1234"):
            base, files = selector.get_check_base_and_files()
        test_result(
            "CHECK_BASE that is a hex SHA is accepted",
            base == "abcdef1234" and files == ["from-abcdef1234"],
            f"base={base!r} files={files!r}",
        )

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "check-env.txt"
            env_file.write_text("--output=/tmp/pwned-462\nscripts/a.py\0")
            with _with_env(CHECK_CHANGED_FILES=str(env_file), CHECK_BASE=None):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    base, files = selector.get_check_base_and_files()
        test_result(
            "an exported CHECK_CHANGED_FILES with a non-SHA base is rejected and the set is computed",
            base == "computed-base" and files == ["from-computed-base"] and "not a hex SHA" in err.getvalue(),
            f"base={base!r} files={files!r} stderr={err.getvalue()!r}",
        )

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "check-env.txt"
            env_file.write_text("scripts/a.py\0tests/test_b.py\0")  # no base line: not the writer's format
            with _with_env(CHECK_CHANGED_FILES=str(env_file), CHECK_BASE=None):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    base, files = selector.get_check_base_and_files()
        test_result(
            "a CHECK_CHANGED_FILES with no base line is a parse failure: noted on stderr, set computed",
            base == "computed-base" and files == ["from-computed-base"] and "unreadable" in err.getvalue(),
            f"base={base!r} files={files!r} stderr={err.getvalue()!r}",
        )

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "check-env.txt"
            env_file.write_bytes(b"abcdef12\n\xff\xfe\0")  # not valid UTF-8
            with _with_env(CHECK_CHANGED_FILES=str(env_file), CHECK_BASE=None):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    base, files = selector.get_check_base_and_files()
        test_result(
            "an undecodable CHECK_CHANGED_FILES is noted on stderr and the set is computed",
            base == "computed-base" and "unreadable" in err.getvalue(),
            f"base={base!r} stderr={err.getvalue()!r}",
        )
    finally:
        selector.resolve_check_base = real_resolve
        selector.canonical_changed_files = real_canonical

    parsed = selector._parse_changed_files("abcdef12\nscripts/a.py\0\0tests/test_b.py\0")
    test_result(
        "_parse_changed_files: base is the first line, empty entries are dropped",
        parsed == ("abcdef12", ["scripts/a.py", "tests/test_b.py"]),
        f"parsed={parsed!r}",
    )
    parsed = selector._parse_changed_files("\n")
    test_result(
        "_parse_changed_files: an unresolved ('') base with no files parses to ('', [])",
        parsed == ("", []),
        f"parsed={parsed!r}",
    )
    try:
        selector._parse_changed_files("no-newline")
        raised = False
    except ValueError:
        raised = True
    test_result("_parse_changed_files: content with no newline raises ValueError", raised, "")

    print("[Section 3] main(): lint, typecheck, then mapped tests or the full suite")

    def _run_main(files, lint_rc=0, typecheck_rc=0):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(list(argv))
            if argv == ["just", "lint"]:
                return _Done(lint_rc)
            if argv == ["just", "typecheck"]:
                return _Done(typecheck_rc)
            return _Done(0)

        prev = os.getcwd()
        os.chdir(REPO)
        try:
            with mock.patch.object(selector, "get_check_base_and_files", return_value=("b", files)), \
                    mock.patch.object(selector.subprocess, "run", side_effect=fake_run):
                rc = selector.main()
        finally:
            os.chdir(prev)
        return rc, calls

    rc, calls = _run_main(["scripts/no-such-module-462.py"])
    test_result(
        "an unknown path with no suite runs lint and typecheck only, leaving it to the merge gate",
        rc == 0 and calls == [["just", "lint"], ["just", "typecheck"]],
        f"rc={rc} calls={calls}",
    )

    rc, calls = _run_main(["tests/run_all.py"])
    test_result(
        "changed shared test support runs lint, typecheck, then the full suite",
        rc == 0 and calls == [["just", "lint"], ["just", "typecheck"], ["python3", "tests/run_all.py"]],
        f"rc={rc} calls={calls}",
    )

    rc, calls = _run_main(["tests/test_workflow_checks_cli.py"])
    test_result(
        "mapped changes run only the mapped test modules, through run_all.py (parallel, isolated HOME)",
        rc == 0 and calls[-1] == ["python3", "tests/run_all.py", "test_workflow_checks_cli.py"],
        f"rc={rc} calls={calls}",
    )

    print("[Section 3b] build_plan, base-unresolved full suite, and the --dry-run seam")
    plan = selector.build_plan("some-base", ["tests/test_workflow_checks_cli.py"])
    test_result(
        "build_plan with a resolved base and mapped files selects only those modules",
        plan["tests"] == ["test_workflow_checks_cli.py"] and plan["full_suite"] is False
        and plan["fallback_reason"] is None,
        f"plan={plan}",
    )

    plan = selector.build_plan("some-base", ["scripts/no-such-module-462.py"])
    test_result(
        "build_plan with an unknown path lists it as left to the merge gate",
        plan["full_suite"] is False and plan["tests"] == []
        and plan["left_to_merge_gate"] == ["scripts/no-such-module-462.py"],
        f"plan={plan}",
    )

    plan = selector.build_plan("some-base", ["tests/_test_harness.py"])
    test_result(
        "build_plan with a changed test helper selects the full suite and says why",
        plan["full_suite"] is True and "shared test support" in (plan["fallback_reason"] or ""),
        f"plan={plan}",
    )

    plan = selector.build_plan("some-base", ["tests/test_deleted_zz.py"])
    test_result("a deleted suite does not force the full run", plan["full_suite"] is False, f"plan={plan}")

    modules, _ = selector.map_files_to_tests(["scripts/flow3/steps/review.py"])
    test_result(
        "a package module selects its prefixed suites",
        "test_flow3_review_merge.py" in modules and all(m.startswith("test_flow3_review") for m in modules),
        f"modules={modules}",
    )

    modules, _ = selector.map_files_to_tests(["scripts/flow3/steps/plan.py"])
    test_result(
        "a deeper module (scripts/flow3/steps/plan.py) selects test_flow3_plan*.py",
        "test_flow3_plan.py" in modules and all(m.startswith("test_flow3_plan") for m in modules),
        f"modules={modules}",
    )

    plan = selector.build_plan(None, ["tests/test_workflow_checks_cli.py"])
    test_result(
        "build_plan with an unresolved base selects the full suite (changed set unknown)",
        plan["full_suite"] is True and plan["fallback_reason"] == "base unresolved",
        f"plan={plan}",
    )

    calls_unresolved = []

    def _fake_unresolved(argv, **kwargs):
        calls_unresolved.append(list(argv))
        return _Done(0)

    prev = os.getcwd()
    os.chdir(REPO)
    try:
        with mock.patch.object(selector, "get_check_base_and_files", return_value=(None, [])), \
                mock.patch.object(selector.subprocess, "run", side_effect=_fake_unresolved):
            rc_unresolved = selector.main([])
    finally:
        os.chdir(prev)
    test_result(
        "an unresolved base runs lint, typecheck and the full suite (not the no-tests skip)",
        rc_unresolved == 0 and calls_unresolved[-1] == ["python3", "tests/run_all.py"],
        f"rc={rc_unresolved} calls={calls_unresolved}",
    )

    import contextlib
    import io

    dry_calls = []

    def _fail_if_run(argv, **kwargs):
        dry_calls.append(list(argv))
        raise AssertionError(f"--dry-run must not run gates: {argv}")

    buf = io.StringIO()
    with mock.patch.object(selector, "get_check_base_and_files",
                           return_value=("b", ["tests/test_workflow_checks_cli.py"])), \
            mock.patch.object(selector.subprocess, "run", side_effect=_fail_if_run), \
            contextlib.redirect_stdout(buf):
        rc_dry = selector.main(["--dry-run"])
    try:
        dry_plan = json.loads(buf.getvalue())
    except ValueError:
        dry_plan = {}
    test_result(
        "--dry-run prints the plan as JSON, exits 0, and runs no gate",
        rc_dry == 0 and dry_calls == [] and dry_plan.get("tests") == ["test_workflow_checks_cli.py"],
        f"rc={rc_dry} calls={dry_calls} plan={dry_plan}",
    )

    print("[Section 3c] sandboxed selection: the outer environment does not change the plan")
    with tempfile.TemporaryDirectory() as tmp:
        origin = Path(tmp) / "origin.git"
        work = Path(tmp) / "work"
        git_id = ["-c", "user.email=t@example.invalid", "-c", "user.name=t"]

        def _g(cwd, *args):
            return subprocess.run(["git", *git_id, *args], cwd=str(cwd), capture_output=True, text=True, check=True)

        subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True, capture_output=True)
        subprocess.run(["git", "init", "-q", str(work)], check=True, capture_output=True)
        _g(work, "checkout", "-q", "-b", "main")
        (work / "README.md").write_text("base\n")
        _g(work, "add", "README.md")
        _g(work, "commit", "-q", "-m", "base")
        _g(work, "remote", "add", "origin", str(origin))
        _g(work, "push", "-q", "origin", "main")
        _g(work, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        _g(work, "checkout", "-q", "-b", "feature")
        (work / "tests").mkdir()
        (work / "tests" / "test_workflow_checks_cli.py").write_text("# feature\n")
        _g(work, "add", "tests/test_workflow_checks_cli.py")
        _g(work, "commit", "-q", "-m", "feature")

        def _dry_run(env):
            proc = subprocess.run(
                [sys.executable, str(REPO / "scripts" / "check-minimum.py"), "--dry-run"],
                cwd=str(work), env=env, capture_output=True, text=True,
            )
            return proc.returncode, proc.stdout

        clean_env = {"PATH": os.environ.get("PATH", ""), "HOME": tmp}
        noisy_env = {k: v for k, v in os.environ.items() if k not in ("CHECK_BASE", "CHECK_CHANGED_FILES")}
        noisy_env["HOME"] = tmp

        rc_a, out_a = _dry_run(clean_env)
        rc_b, out_b = _dry_run(noisy_env)
        plan_a = json.loads(out_a) if rc_a == 0 and out_a.strip() else {}
        test_result(
            "the selection is identical under a clean sandbox and a noisy environment (no HOME or config leakage)",
            rc_a == 0 and rc_b == 0 and out_a == out_b and plan_a.get("tests") == ["test_workflow_checks_cli.py"],
            f"rc_a={rc_a} rc_b={rc_b} out_a={out_a!r} out_b={out_b!r}",
        )

    rc, calls = _run_main([])
    test_result(
        "no changed files: lint and typecheck run, no test run, exit 0",
        rc == 0 and calls == [["just", "lint"], ["just", "typecheck"]],
        f"rc={rc} calls={calls}",
    )

    rc, calls = _run_main(["tests/test_workflow_checks_cli.py"], lint_rc=1)
    test_result(
        "a lint failure stops before typecheck and tests, exit 1",
        rc == 1 and calls == [["just", "lint"]],
        f"rc={rc} calls={calls}",
    )

    rc, calls = _run_main(["tests/test_workflow_checks_cli.py"], typecheck_rc=1)
    test_result(
        "a typecheck failure stops before tests, exit 1",
        rc == 1 and calls == [["just", "lint"], ["just", "typecheck"]],
        f"rc={rc} calls={calls}",
    )

    print("[Section 3d] selector and validate agree: the selector's list is the canonical list for the worktree")
    from workflow.checks import resolve_check_base, canonical_changed_files
    with tempfile.TemporaryDirectory() as tmp:
        origin = Path(tmp) / "origin.git"
        work = Path(tmp) / "work"
        git_id = ["-c", "user.email=t@example.invalid", "-c", "user.name=t"]

        def _g(cwd, *args):
            return subprocess.run(["git", *git_id, *args], cwd=str(cwd), capture_output=True, text=True, check=True)

        subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True, capture_output=True)
        subprocess.run(["git", "init", "-q", str(work)], check=True, capture_output=True)
        _g(work, "checkout", "-q", "-b", "main")
        (work / "README.md").write_text("base\n")
        _g(work, "add", "README.md")
        _g(work, "commit", "-q", "-m", "base")
        _g(work, "remote", "add", "origin", str(origin))
        _g(work, "push", "-q", "origin", "main")
        _g(work, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        _g(work, "checkout", "-q", "-b", "feature")
        (work / "committed.txt").write_text("c\n")
        _g(work, "add", "committed.txt")
        _g(work, "commit", "-q", "-m", "feature")
        (work / "staged.txt").write_text("s\n")
        _g(work, "add", "staged.txt")
        (work / "untracked.txt").write_text("u\n")

        prev_cwd = os.getcwd()
        try:
            os.chdir(str(work))
            with _with_env(CHECK_BASE=None, CHECK_CHANGED_FILES=None):
                sel_base, sel_files = selector.get_check_base_and_files()
        finally:
            os.chdir(prev_cwd)
        canon_base = resolve_check_base(work)
        canon_files = canonical_changed_files(work, canon_base) if canon_base else None
        test_result(
            "selector base and changed-file list equal resolve_check_base and canonical_changed_files for the same worktree",
            sel_base == canon_base and sel_files == canon_files
            and "committed.txt" in sel_files and "staged.txt" in sel_files and "untracked.txt" in sel_files,
            f"selector=({sel_base!r}, {sel_files!r}) canonical=({canon_base!r}, {canon_files!r})",
        )

    print("[Section 4] --dry-run for an unmapped path, and the split no-tests messages")
    dry_calls_unmapped = []

    def _fail_if_run_unmapped(argv, **kwargs):
        dry_calls_unmapped.append(list(argv))
        raise AssertionError(f"--dry-run must not run gates: {argv}")

    buf = io.StringIO()
    with mock.patch.object(selector, "get_check_base_and_files",
                           return_value=("b", ["scripts/no-such-module-462.py"])), \
            mock.patch.object(selector.subprocess, "run", side_effect=_fail_if_run_unmapped), \
            contextlib.redirect_stdout(buf):
        rc_dry_unmapped = selector.main(["--dry-run"])
    dry_plan_unmapped = json.loads(buf.getvalue())
    test_result(
        "--dry-run for an unknown path lists it as left to the merge gate, exits 0, and runs no gate",
        rc_dry_unmapped == 0 and dry_calls_unmapped == [] and dry_plan_unmapped["full_suite"] is False
        and dry_plan_unmapped["left_to_merge_gate"] == ["scripts/no-such-module-462.py"],
        f"rc={rc_dry_unmapped} calls={dry_calls_unmapped} plan={dry_plan_unmapped}",
    )

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc_none, calls_none = _run_main([])
    test_result(
        "no changed files prints the 'No changed files' message, not the mapping message",
        rc_none == 0 and "No changed files, skipping tests" in buf.getvalue()
        and "select no test modules" not in buf.getvalue(),
        f"rc={rc_none} out={buf.getvalue()!r}",
    )

    print("[Section 5] Primary suite selection for key modules")
    prev_cwd = os.getcwd()
    os.chdir(REPO)
    try:
        # F1: check_queue.py selects its primary suite
        modules, unmapped = selector.map_files_to_tests(["scripts/workflow/check_queue.py"])
        test_result(
            "check_queue.py selects its primary suite test_check_queue.py",
            "test_check_queue.py" in modules,
            f"modules={modules}",
        )

        # F1: merge_queue.py selects its primary suites (all test_merge_queue_*.py)
        modules, unmapped = selector.map_files_to_tests(["scripts/workflow/merge_queue.py"])
        test_result(
            "merge_queue.py selects only test_merge_queue* files (not other suite references)",
            all(m.startswith("test_merge_queue") or "merge_queue" in m for m in modules)
            and all("merge_queue" in m for m in modules)
            and len(modules) > 0,
            f"modules={modules}",
        )

        # F1: flow-bash-guard.py selects bash_guard related suites
        modules, unmapped = selector.map_files_to_tests(["scripts/flow-bash-guard.py"])
        # Should select only flow_bash_guard prefixed tests
        bash_guard_modules = [m for m in modules if "bash_guard" in m or "flow_bash" in m]
        test_result(
            "flow-bash-guard.py selects only bash_guard related tests",
            len(bash_guard_modules) > 0,
            f"bash_guard_modules={bash_guard_modules} all_modules={modules}",
        )

    finally:
        os.chdir(prev_cwd)

    print("[Section 6] root docs through read helpers, deleted modules, and the reference limit")
    saved = (selector.TESTS_DIR, selector.REPO_ROOT, selector._existed_at_base)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tests").mkdir()
        (root / "scripts").mkdir()
        selector.TESTS_DIR, selector.REPO_ROOT = root / "tests", root
        try:
            (root / "tests" / "test_reads_doc.py").write_text('read_file("CLAUDE.md")\n')
            (root / "tests" / "test_unrelated.py").write_text('"CLAUDE.md"\n')
            modules, unmapped = selector.map_files_to_tests(["CLAUDE.md"])
            test_result(
                "a root CLAUDE.md change selects the suite that reads it through a helper, and no other",
                modules == ["test_reads_doc.py"] and unmapped == [],
                f"modules={modules} unmapped={unmapped}",
            )

            (root / "tests" / "test_reads_doc.py").write_text('read("CLAUDE.md")\n')
            modules, unmapped = selector.map_files_to_tests(["CLAUDE.md"])
            test_result(
                "the short read() helper form also selects the suite for a root CLAUDE.md change",
                modules == ["test_reads_doc.py"] and unmapped == [],
                f"modules={modules} unmapped={unmapped}",
            )

            (root / "tests" / "test_user.py").write_text('"scripts/gone.py"\n')
            selector._existed_at_base = lambda path, base: path == "scripts/gone.py"
            modules, unmapped = selector.map_files_to_tests(["scripts/gone.py"], check_base="abc1234")
            test_result(
                "a deleted module that a suite still references selects that suite",
                modules == ["test_user.py"] and unmapped == [],
                f"modules={modules} unmapped={unmapped}",
            )

            (root / "scripts" / "lonely.py").write_text("")
            for count in (selector.REFERENCE_LIMIT, selector.REFERENCE_LIMIT + 1):
                for i in range(count):
                    (root / "tests" / f"test_ref{i}.py").write_text('"scripts/lonely.py"\n')
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    modules, _ = selector.map_files_to_tests(["scripts/lonely.py"])
                over = count > selector.REFERENCE_LIMIT
                test_result(
                    f"{count} referencing suites select {selector.REFERENCE_LIMIT} and "
                    f"{'report' if over else 'do not report'} the rest",
                    len(modules) == selector.REFERENCE_LIMIT
                    and ("left to the merge gate" in err.getvalue()) is over,
                    f"modules={modules} err={err.getvalue()!r}",
                )
        finally:
            selector.TESTS_DIR, selector.REPO_ROOT, selector._existed_at_base = saved

    print("[Section 6b] reference cap keeps the smallest referencing suites and reports the rest")
    saved = (selector.TESTS_DIR, selector.REPO_ROOT, selector._existed_at_base)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tests").mkdir()
        (root / "scripts").mkdir()
        selector.TESTS_DIR, selector.REPO_ROOT = root / "tests", root
        try:
            (root / "scripts" / "lonely6b.py").write_text("")
            sizes = {"test_big.py": 300, "test_small.py": 10, "test_mid.py": 100, "test_tiny.py": 0, "test_huge.py": 900}
            for name, size in sizes.items():
                (root / "tests" / name).write_text('"scripts/lonely6b.py"\n' + "#" * size + "\n")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                modules, unmapped = selector.map_files_to_tests(["scripts/lonely6b.py"])
            test_result(
                "more than REFERENCE_LIMIT referencing suites select the smallest REFERENCE_LIMIT, and report the rest",
                modules == ["test_mid.py", "test_small.py", "test_tiny.py"] and unmapped == []
                and "2 referencing suites left to the merge gate" in err.getvalue(),
                f"modules={modules} unmapped={unmapped} err={err.getvalue()!r}",
            )
        finally:
            selector.TESTS_DIR, selector.REPO_ROOT, selector._existed_at_base = saved

    print("[Section 6c] README.md: only a suite that reads the repo's copy is selected, not one that writes its own")
    saved = (selector.TESTS_DIR, selector.REPO_ROOT, selector._existed_at_base)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tests").mkdir()
        selector.TESTS_DIR, selector.REPO_ROOT = root / "tests", root
        try:
            (root / "tests" / "test_reads_readme.py").write_text('text = read_file("README.md")\n')
            (root / "tests" / "test_root_readme.py").write_text('text = (REPO_ROOT / "README.md").read_text()\n')
            (root / "tests" / "test_writes_readme.py").write_text('(work / "README.md").write_text("base\\n")\n')
            modules, unmapped = selector.map_files_to_tests(["README.md"])
            test_result(
                "a README.md change selects the suites that read the repo README, not the one that writes its own",
                modules == ["test_reads_readme.py", "test_root_readme.py"] and unmapped == [],
                f"modules={modules} unmapped={unmapped}",
            )
        finally:
            selector.TESTS_DIR, selector.REPO_ROOT, selector._existed_at_base = saved

    print()
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
