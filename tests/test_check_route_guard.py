#!/usr/bin/env python3
"""
Tests for scripts/check-route-guard.py, the PreToolUse hook that sends raw check commands
(npm test, pytest, cargo test, ...) through check-queue.py.

Covers deny and allow cases, directory arguments, the env gates, fail-open behaviour, the deny
message, the rerun round trip, and the per-repo command cache.

Run with: python3 tests/test_check_route_guard.py
"""

import contextlib
import importlib.util
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import Harness, REPO_ROOT

SCRIPTS = REPO_ROOT / "scripts"
HOOK = SCRIPTS / "check-route-guard.py"
BASH_GUARD = SCRIPTS / "flow-bash-guard.py"
CHECK_QUEUE_CALL = "python3 ~/.claude/scripts/check-queue.py run"

GATE_VARS = ("CLAUDE_CHECK_ROUTE", "CLAUDE_CHECK_QUEUE_HELD")

DENY = [
    "npm test", "npm ci", "npm run check", "npm run typecheck", "npm run test",
    "npx tsc --noEmit", "just check", "just test", "pytest", "pytest -q", "pytest -k foo",
    "uv run pytest", "python3 -m pytest -x", "cargo test", "cargo test foo", "cargo clippy",
    "bun test", "ls && npm test", "npm test; ls", "npm test | tail", "npm test 2>&1 | tee out.log",
    "echo $(npm test)", "timeout 600 npm test", "FOO=1 npm test",
    "check-queue.py run -- 'npm test' && npm test",
]

ALLOW = [
    "pytest tests/test_x.py", "uv run pytest tests/test_x.py::test_a", "bun test a.test.ts",
    "npm test -- a.test.js", "just check-minimum", "echo 'npm test'",
    "git commit -m 'run npm test'", "grep pytest file | wc -l",
    "python3 ~/.claude/scripts/check-queue.py run --label x -- 'npm test'",
    "uv run /abs/scripts/check-queue.py run -- npm test",
    "cd d && python3 $HOME/.claude/scripts/check-queue.py run -- 'pytest'",
    "python3 scripts/checks.py validate", "ls", "git status",
]


def make_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path


def make_env(root, extra=None, remove=()):
    env = dict(os.environ)
    for name in GATE_VARS:
        env.pop(name, None)
    env["CLAUDE_CHECK_MAX_CONCURRENT"] = "1"
    env["CLAUDE_CHECK_ROUTE_CACHE_DIR"] = str(root / "route-cache")
    env["CLAUDE_CHECK_QUEUE_DIR"] = str(root / "queue")
    env.update(extra or {})
    for name in remove:
        env.pop(name, None)
    return env


def bash_payload(command, cwd):
    return json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)})


def run_script(script, stdin_text, cwd, env, args=()):
    result = subprocess.run(
        [sys.executable, str(script), *args],
        input=stdin_text, capture_output=True, text=True, cwd=str(cwd), env=env, timeout=60,
    )
    return result.returncode, result.stderr


def run_hook(command, cwd, env, script=HOOK):
    return run_script(script, bash_payload(command, cwd), cwd, env)


def load_hook():
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("check_route_guard_under_test", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def extract_rerun(stderr):
    """Pull the rerun command out of a deny message: `cd <dir> && python3 ... run --label L -- '<cmd>'`."""
    idx = stderr.index(CHECK_QUEUE_CALL)
    start = idx
    if stderr[:idx].rstrip().endswith("&&"):
        start = stderr.rindex("cd ", 0, idx)
    tail_start = stderr.index("-- ", idx) + 3
    tail = stderr[tail_start:]
    stream = io.StringIO(tail)
    lexer = shlex.shlex(stream, posix=True)
    lexer.whitespace_split = True
    lexer.get_token()
    consumed = tail[:stream.tell()].rstrip()
    return stderr[start:tail_start] + consumed


def call_main(module, payload_text, cwd, env_overrides):
    """Run module.main() in process. Returns (exit code, stderr)."""
    saved_env = dict(os.environ)
    saved_cwd = os.getcwd()
    saved_stdin, saved_argv = sys.stdin, sys.argv
    err = io.StringIO()
    code = None
    try:
        os.chdir(str(cwd))
        for name in GATE_VARS:
            os.environ.pop(name, None)
        os.environ.update(env_overrides)
        sys.stdin = io.StringIO(payload_text)
        sys.argv = [str(HOOK)]
        with contextlib.redirect_stderr(err):
            try:
                code = module.main()
            except SystemExit as exc:
                code = exc.code
    finally:
        sys.stdin, sys.argv = saved_stdin, saved_argv
        os.chdir(saved_cwd)
        os.environ.clear()
        os.environ.update(saved_env)
    return (0 if code is None else code), err.getvalue()


def patch_resolver(func):
    """Replace resolve_named_command in every loaded copy of workflow/checks.py. Returns a restore callable."""
    sys.path.insert(0, str(REPO_ROOT))
    from scripts.workflow import checks as _checks  # noqa: F401  (make sure it is loaded)
    checks_file = (REPO_ROOT / "scripts" / "workflow" / "checks.py").resolve()
    patched = []
    for mod in list(sys.modules.values()):
        mod_file = getattr(mod, "__file__", None)
        if mod_file and hasattr(mod, "resolve_named_command") and Path(mod_file).resolve() == checks_file:
            patched.append((mod, mod.resolve_named_command))
            mod.resolve_named_command = func

    def restore():
        for mod, original in patched:
            mod.resolve_named_command = original

    return restore


def section_deny_allow(h, root, repo):
    print("[T3] Raw check commands are denied")
    env = make_env(root)
    for command in DENY:
        code, stderr = run_hook(command, repo, env)
        h.test_result(f"deny: {command!r}", code == 2, f"exit {code}, stderr={stderr!r}")
        h.test_result(
            f"deny message prefix: {command!r}", stderr.startswith("check-route:"), f"stderr={stderr!r}"
        )

    print()
    print("[T4] Routed and non-check commands are allowed")
    for command in ALLOW:
        code, stderr = run_hook(command, repo, env)
        h.test_result(
            f"allow: {command!r}", code == 0 and stderr == "", f"exit {code}, stderr={stderr!r}"
        )

    print()
    print("[T5] Directory arguments do not exempt")
    for command in ("pytest tests/", "pytest tests/unit"):
        code, stderr = run_hook(command, repo, env)
        h.test_result(f"deny: {command!r}", code == 2, f"exit {code}, stderr={stderr!r}")


def section_gates(h, root, repo):
    print("[T6] Gates")
    for extra in (
        {"CLAUDE_CHECK_ROUTE": "0"},
        {"CLAUDE_CHECK_QUEUE_HELD": "somekey"},
        {"CLAUDE_CHECK_MAX_CONCURRENT": "0"},
    ):
        code, stderr = run_hook("npm test", repo, make_env(root, extra))
        h.test_result(f"allowed with {extra}", code == 0, f"exit {code}, stderr={stderr!r}")

    for extra in (
        {"CLAUDE_CHECK_ROUTE": "1"},
        {"CLAUDE_CHECK_ROUTE": ""},
        {"CLAUDE_CHECK_ROUTE": "false"},
        {"CLAUDE_CHECK_QUEUE_HELD": ""},
    ):
        code, stderr = run_hook("npm test", repo, make_env(root, extra))
        h.test_result(f"still denied with {extra}", code == 2, f"exit {code}, stderr={stderr!r}")

    code, stderr = run_hook("CLAUDE_CHECK_QUEUE_HELD=1 npm test", repo, make_env(root))
    h.test_result(
        "inline CLAUDE_CHECK_QUEUE_HELD=1 does not open the gate", code == 2, f"exit {code}, stderr={stderr!r}"
    )


def section_fail_open(h, root, repo):
    print("[T7] Fail open")
    env = make_env(root)
    deep = "(" * 70 + "npm test" + ")" * 70
    raw_cases = [
        ("empty stdin", ""),
        ("non-JSON stdin", "not json at all"),
        ("JSON list", json.dumps(["npm test"])),
        ("tool_name Read", json.dumps({"tool_name": "Read", "tool_input": {"command": "npm test"}, "cwd": str(repo)})),
        ("missing command", json.dumps({"tool_name": "Bash", "tool_input": {}, "cwd": str(repo)})),
        ("unterminated quote", bash_payload("npm test 'oops", repo)),
        ("unclosed $(", bash_payload("echo $(npm test", repo)),
        ("nesting deeper than 64", bash_payload(deep, repo)),
        ("heredoc containing npm test", bash_payload("cat <<EOF\nnpm test\nEOF", repo)),
    ]
    for name, text in raw_cases:
        code, stderr = run_script(HOOK, text, repo, env)
        h.test_result(f"{name}: exit 0, empty stderr", code == 0 and stderr == "", f"exit {code}, stderr={stderr!r}")

    module = load_hook()

    def boom(_dir):
        raise RuntimeError("boom")

    # A command only the repo's own config marks heavy, so the hook must reach repo_commands_for.
    # (npm test is on the static list and is denied before the lookup runs.)
    own = make_repo(root / "fail-open-own")
    (own / ".claude").mkdir()
    (own / ".claude" / "project.yaml").write_text("commands:\n  check: make ci\n")
    own_env = make_env(root, {"CLAUDE_CHECK_ROUTE_CACHE_DIR": str(root / "fail-open-cache")})
    code, stderr = call_main(module, bash_payload("make ci", own), own, own_env)
    h.test_result("control: make ci from the repo's config is denied", code == 2, f"exit {code}, stderr={stderr!r}")

    original = module.repo_commands_for
    module.repo_commands_for = boom
    try:
        code, stderr = call_main(module, bash_payload("make ci", own), own, own_env)
    finally:
        module.repo_commands_for = original
    h.test_result("repo_commands_for raising: main exits 0", code == 0, f"exit {code}, stderr={stderr!r}")

    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "check-route-guard.py"
        shutil.copy(HOOK, copy)
        code, stderr = run_hook("npm test", repo, env, script=copy)
        h.test_result("copy without shell_split.py exits 0", code == 0, f"exit {code}, stderr={stderr!r}")


def section_message(h, root, repo_parent):
    print("[T8] Deny message")
    repo = make_repo(repo_parent / "wt")
    (repo / "sub").mkdir()
    (repo / "a" / "b").mkdir(parents=True)
    env = make_env(root)

    code, stderr = run_hook("cd sub && npm test", repo, env)
    expected = f"rerun cd {shlex.quote(str(repo / 'sub'))} && {CHECK_QUEUE_CALL} --label wt -- 'cd sub && npm test'"
    h.test_result("cd sub && npm test: exit 2", code == 2, f"exit {code}")
    h.test_result(
        "message holds the exact rerun command",
        expected in stderr or expected.replace("rerun ", "", 1) in stderr,
        f"expected {expected!r} in {stderr!r}",
    )
    h.test_result("message mentions background", "background" in stderr.lower(), stderr)
    h.test_result("message mentions waiting", "wait" in stderr.lower(), stderr)
    h.test_result("message names CLAUDE_CHECK_ROUTE=0", "CLAUDE_CHECK_ROUTE=0" in stderr, stderr)

    code, stderr = run_hook("cd a && cd b && npm test", repo, env)
    expected = (
        f"cd {shlex.quote(str(repo / 'a' / 'b'))} && {CHECK_QUEUE_CALL} --label wt -- 'cd a && cd b && npm test'"
    )
    h.test_result("cd a && cd b resolves to a/b", code == 2 and expected in stderr, f"exit {code}, stderr={stderr!r}")

    for command in ("cd $X && npm test", "cd missing && npm test"):
        code, stderr = run_hook(command, repo, env)
        h.test_result(f"allowed: {command!r}", code == 0, f"exit {code}, stderr={stderr!r}")


def section_round_trip(h, root, repo):
    print("[T9] Round trip")
    env = make_env(root)
    commands = [
        "npm test",
        "npm test -- -t 'foo'",
        "npm test $VAR",
        "ls && npm test",
        "echo hi\nnpm test",
    ]
    for command in commands:
        code, stderr = run_hook(command, repo, env)
        if code != 2:
            h.test_result(f"denied first: {command!r}", False, f"exit {code}, stderr={stderr!r}")
            continue
        try:
            rerun = extract_rerun(stderr)
            tokens = shlex.split(rerun)
        except Exception as exc:  # noqa: BLE001
            h.test_result(f"rerun extractable: {command!r}", False, f"{exc!r} in {stderr!r}")
            continue
        h.test_result(f"last token is the original command: {command!r}", tokens[-1] == command, f"{tokens[-1]!r}")
        code, stderr = run_hook(rerun, repo, env)
        h.test_result(f"rerun passes the hook: {command!r}", code == 0, f"exit {code}, stderr={stderr!r}")
        code, stderr = run_script(
            BASH_GUARD, bash_payload(rerun, repo), repo, env, args=("--agent", "flow-implement")
        )
        h.test_result(f"rerun passes flow-bash-guard: {command!r}", code == 0, f"exit {code}, stderr={stderr!r}")


def section_repo_commands(h, root):
    print("[T10] Repo commands")
    proj = make_repo(root / "proj")
    claude_dir = proj / ".claude"
    claude_dir.mkdir()
    yaml_path = claude_dir / "project.yaml"
    yaml_path.write_text("commands:\n  check: make ci\n")

    env = make_env(root)
    code, stderr = run_hook("make ci", proj, env)
    h.test_result("make ci is denied", code == 2, f"exit {code}, stderr={stderr!r}")
    code, stderr = run_hook("make lint", proj, env)
    h.test_result("make lint is allowed", code == 0, f"exit {code}, stderr={stderr!r}")

    module = load_hook()
    saved = os.environ.get("CLAUDE_CHECK_ROUTE_CACHE_DIR")

    def with_cache(path):
        os.environ["CLAUDE_CHECK_ROUTE_CACHE_DIR"] = str(path)

    calls = []

    def counting(worktree, main_worktree, key):
        calls.append(key)
        return "make ci" if key == "check" else None

    def raising(worktree, main_worktree, key):
        raise RuntimeError("resolver blew up")

    restore = patch_resolver(counting)
    try:
        cache = root / "cache10"
        with_cache(cache)
        first = module.repo_commands_for(str(proj))
        n1 = len(calls)
        h.test_result("first call resolves", n1 > 0 and "make ci" in first, f"calls={calls}, got {first}")
        second = module.repo_commands_for(str(proj))
        h.test_result("second call is cached", len(calls) == n1 and second == first, f"calls={calls}, got {second}")

        st = yaml_path.stat()
        os.utime(yaml_path, (st.st_atime + 100, st.st_mtime + 100))
        module.repo_commands_for(str(proj))
        n3 = len(calls)
        h.test_result("new mtime re-resolves", n3 > n1, f"calls={calls}")

        cache_files = [p for p in cache.rglob("*") if p.is_file()]
        h.test_result("cache file written under CLAUDE_CHECK_ROUTE_CACHE_DIR", bool(cache_files), f"{cache}")
        for p in cache_files:
            p.write_text("garbage {{{ not json")
        try:
            result = module.repo_commands_for(str(proj))
            h.test_result("garbage cache is a miss, not an error", len(calls) > n3 and isinstance(result, list), f"calls={calls}, got {result}")
        except Exception as exc:  # noqa: BLE001
            h.test_result("garbage cache is a miss, not an error", False, f"raised {exc!r}")

        # Only the cache dir is written to.
        fresh_proj = make_repo(root / "proj2")
        (fresh_proj / ".claude").mkdir()
        (fresh_proj / ".claude" / "project.yaml").write_text("commands:\n  check: make ci\n")
        before = sorted(str(p) for p in fresh_proj.rglob("*") if ".git" not in p.parts)
        with_cache(root / "cache10b")
        module.repo_commands_for(str(fresh_proj))
        after = sorted(str(p) for p in fresh_proj.rglob("*") if ".git" not in p.parts)
        h.test_result("repo dir is untouched", before == after, f"{before} -> {after}")
        h.test_result("queue dir is untouched", not (root / "queue").exists() or not any((root / "queue").rglob("*")), "queue dir has files")
    finally:
        restore()

    restore = patch_resolver(raising)
    try:
        with_cache(root / "cache10c")
        try:
            result = module.repo_commands_for(str(proj))
            h.test_result("resolver raising gives []", result == [], f"got {result}")
        except Exception as exc:  # noqa: BLE001
            h.test_result("resolver raising gives []", False, f"raised {exc!r}")
    finally:
        restore()
        if saved is None:
            os.environ.pop("CLAUDE_CHECK_ROUTE_CACHE_DIR", None)
        else:
            os.environ["CLAUDE_CHECK_ROUTE_CACHE_DIR"] = saved


def main():
    h = Harness("CHECK ROUTE GUARD")
    with tempfile.TemporaryDirectory() as raw:
        root = Path(os.path.realpath(raw))
        repo = make_repo(root / "repo")
        section_deny_allow(h, root, repo)
        print()
        section_gates(h, root, repo)
        print()
        section_fail_open(h, root, repo)
        print()
        section_message(h, root, root / "R")
        print()
        section_round_trip(h, root, repo)
        print()
        section_repo_commands(h, root)
    print()
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
