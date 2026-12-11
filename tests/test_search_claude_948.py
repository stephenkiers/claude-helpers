#!/usr/bin/env python3
"""
Tests for issue #948: search-claude must not silently return partial results.

Covers long transcript paths on macOS, the exit-3 "search incomplete" contract of
search-claude.sh, the worker's argument contract, and how commands/search-claude.md
presents an incomplete search.

Run with: python3 tests/test_search_claude_948.py
"""

import atexit
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from _tempdirs import temp_dir
from _test_harness import REPO_ROOT, Harness

SCRIPT = REPO_ROOT / "scripts" / "search-claude.sh"
WORKER = REPO_ROOT / "scripts" / "search-claude-worker.sh"
COMMAND_DOC = REPO_ROOT / "commands" / "search-claude.md"
WARNING = "warning: search incomplete"

h = Harness("SEARCH-CLAUDE INCOMPLETE-RESULTS TEST SUITE (#948)")
t = h.test_result

ROOT = Path(temp_dir(prefix="sc948-"))


def _cleanup():
    # Restore permissions removed by the unreadable-file tests, then delete.
    for dirpath, dirnames, filenames in os.walk(ROOT):
        for name in dirnames + filenames:
            try:
                os.chmod(os.path.join(dirpath, name), 0o700)
            except OSError:
                pass
    shutil.rmtree(ROOT, ignore_errors=True)


atexit.register(_cleanup)


def new_dir(name):
    return Path(tempfile.mkdtemp(prefix=f"{name}-", dir=ROOT))


def line(text, when=None):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(when or time.time()))
    record = {"type": "user", "message": {"content": text}, "timestamp": stamp}
    return json.dumps(record, separators=(",", ":")) + "\n"


def transcript(directory, text, name=None):
    """Write a one-line transcript; return (session_id, path)."""
    session_id = name or str(uuid.uuid4())
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{session_id}.jsonl"
    path.write_text(line(text), encoding="utf-8")
    return session_id, path


def shim(name, body):
    """Return a new directory holding an executable PATH shim called `name`."""
    directory = new_dir("shim")
    path = directory / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return directory


def base_env(projects=None, path_first=None, path=None):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("SEARCH_CLAUDE_") and k not in ("CLAUDE_CODE_SESSION_ID", "BASH_ENV")}
    # Keep a user's .zshenv from rewriting the PATH under test.
    env["ZDOTDIR"] = str(ROOT)
    if path is not None:
        env["PATH"] = path
    if path_first is not None:
        env["PATH"] = f"{path_first}{os.pathsep}{env['PATH']}"
    if projects is not None:
        env["CLAUDE_PROJECTS_DIR"] = str(projects)
    return env


def execute(cmd, env):
    return subprocess.run(cmd, env=env, capture_output=True, text=True,
                          errors="replace", timeout=60, stdin=subprocess.DEVNULL)


def search(args, env, interpreter=("/bin/bash",), script=SCRIPT):
    return execute([*interpreter, str(script), *args], env)


def warned(result):
    return any(line.startswith(WARNING) for line in result.stderr.splitlines())


def describe(result):
    return f"exit={result.returncode}, stdout={result.stdout[:300]!r}, stderr={result.stderr[:300]!r}"


def incomplete(label, result, *expected_ids):
    t(f"{label}: exit code is 3", result.returncode == 3, describe(result))
    t(f"{label}: warning on stderr", warned(result), describe(result))
    for session_id in expected_ids:
        t(f"{label}: still prints {session_id}", session_id in result.stdout, describe(result))


def have_tac_flag(env):
    return "1" if shutil.which("tac", path=env["PATH"]) else "0"


def run_worker(words, filepath, env, have_tac=None, limit="10"):
    """Call the worker directly; return (result, non-empty record lines)."""
    workdir = new_dir("work")
    cmd = ["bash", str(WORKER), str(workdir), limit, "",
           have_tac or have_tac_flag(env), str(len(words)), *words]
    if filepath is not None:
        cmd.append(str(filepath))
    result = execute(cmd, env)
    records = []
    for output in workdir.iterdir():
        records += [line for line in output.read_text(errors="replace").split("\n") if line]
    return result, records


def test_t1_long_path():
    if sys.platform != "darwin":
        print("SKIP T1: long-path behaviour is specific to BSD xargs on macOS (not darwin)")
        return
    projects = new_dir("t1")
    deep = projects / ("a" * 100) / ("b" * 100) / ("c" * 100)
    long_id, long_path = transcript(deep, "sharedword long")
    t("T1 precondition: long path exceeds 255 bytes", len(os.fsencode(str(long_path))) > 255)

    short_ids = {}
    after = None
    for i in range(200):
        short_id, short_path = transcript(projects / f"s{i}", "sharedword short")
        short_ids[os.fsencode(str(short_path))] = short_id
        listing = execute_bytes(["/usr/bin/find", str(projects), "-name", "*.jsonl", "-print0"])
        order = [p for p in listing.split(b"\0") if p]
        later = [p for p in order[order.index(os.fsencode(str(long_path))) + 1:] if p in short_ids]
        if later:
            after = short_ids[later[0]]
            break
    t("T1 precondition: a short transcript is listed after the long one", after is not None)
    if after is None:
        return

    env = base_env(projects, path=f"/usr/bin:/bin:{os.environ.get('PATH', '')}")
    env["SEARCH_CLAUDE_LIMIT"] = "1000"
    result = search(["sharedword", "--all"], env)
    t("T1: long-path session is returned", long_id in result.stdout, describe(result))
    t("T1: session listed after the long path is returned", after in result.stdout, describe(result))
    t("T1: exit code is 0", result.returncode == 0, describe(result))
    t("T1: no xargs error on stderr", "xargs:" not in result.stderr, describe(result))


def execute_bytes(cmd):
    return subprocess.run(cmd, capture_output=True, timeout=30, check=True).stdout


def test_t2_xargs_failure():
    projects = new_dir("t2")
    first, _ = transcript(projects, "needle one")
    second, _ = transcript(projects, "needle two")
    shims = shim("xargs", f'{shlex.quote(shutil.which("xargs"))} "$@"\nexit 1\n')
    for interpreter in (("/bin/bash",), ("/bin/zsh", "-u")):
        result = search(["needle"], base_env(projects, path_first=shims), interpreter)
        incomplete(f"T2 {' '.join(interpreter)}", result, first, second)


def test_t3_worker_failure():
    scripts = new_dir("t3-scripts")
    shutil.copy(SCRIPT, scripts / "search-claude.sh")
    (scripts / "search-claude-worker.sh").write_text(
        "#!/bin/bash\n"
        'for last; do :; done\n'
        'case "${last##*/}" in *bad*) exit 1 ;; esac\n'
        f'exec bash {shlex.quote(str(WORKER))} "$@"\n',
        encoding="utf-8",
    )
    projects = new_dir("t3")
    transcript(projects, "needle", name="good-session")
    transcript(projects, "needle", name="bad-session")
    result = search(["needle"], base_env(projects), script=scripts / "search-claude.sh")
    incomplete("T3 one worker fails", result, "good-session")


def test_t4_jq_failure():
    projects = new_dir("t4")
    transcript(projects, "needle")
    shims = shim("jq", 'for a in "$@"; do [ "$a" = "-R" ] && exit 5; done\n'
                       f'exec {shlex.quote(shutil.which("jq"))} "$@"\n')
    incomplete("T4 batch jq fails", search(["needle"], base_env(projects, path_first=shims)))


def test_t5_nothing_in_window():
    projects = new_dir("t5")
    old = time.time() - 100 * 86400
    _, path = transcript(projects, "needle")
    path.write_text(line("needle", old), encoding="utf-8")
    os.utime(path, (old, old))

    def check(label, env):
        result = search(["needle", "--days", "1"], env)
        t(f"{label}: exit code is 0", result.returncode == 0, describe(result))
        t(f"{label}: stdout is empty", result.stdout == "", describe(result))
        t(f"{label}: no warning", "warning" not in result.stderr.lower(), describe(result))

    check("T5 no files in window", base_env(projects))

    candidates = [shutil.which("gxargs"),
                  "/opt/homebrew/opt/findutils/libexec/gnubin/xargs",
                  "/usr/local/opt/findutils/libexec/gnubin/xargs"]
    gnu = next((c for c in candidates if c and os.access(c, os.X_OK)), None)
    if gnu is None:
        print("SKIP T5 (GNU part): no gxargs or gnubin xargs installed")
        return
    shims = new_dir("gnu")
    (shims / "xargs").symlink_to(gnu)
    check("T5 no files in window, GNU xargs", base_env(projects, path_first=shims))


def test_t6_worker_contract():
    env = base_env()
    words = ["alphaword", "betaword"]
    projects = new_dir("t6")
    _, one = transcript(projects, "alphaword only")
    _, both = transcript(projects, "alphaword and betaword")

    for label, path in (("no path", None), ("only one word", one),
                        ("missing file", projects / "gone.jsonl")):
        result, records = run_worker(words, path, env)
        t(f"T6 {label}: exit code is 0", result.returncode == 0, describe(result))
        t(f"T6 {label}: writes no records", records == [], f"records={records}")

    result, records = run_worker(words, both, env)
    t("T6 both words: exit code is 0", result.returncode == 0, describe(result))
    t("T6 both words: writes one record",
      len(records) == 1 and "alphaword and betaword" in records[0], f"records={records}")


def test_t7_braces():
    projects = new_dir("t7")
    match, _ = transcript(projects, "contains foo{}bar literally")
    decoy, _ = transcript(projects, "contains foobar and foo bar")
    result = search(["foo{}bar"], base_env(projects))
    t("T7: literal {} text is matched", result.returncode == 0 and match in result.stdout,
      describe(result))
    t("T7: transcript without the text is not matched", decoy not in result.stdout, describe(result))


def test_t8_unreadable():
    if os.geteuid() == 0:
        print("SKIP T8: running as root, chmod 000 does not make files unreadable")
        return
    projects = new_dir("t8-file")
    readable, _ = transcript(projects, "needle")
    _, locked = transcript(projects, "needle")
    locked.chmod(0)
    incomplete("T8 unreadable file", search(["needle"], base_env(projects)), readable)

    projects = new_dir("t8-dir")
    readable, _ = transcript(projects, "needle")
    transcript(projects / "locked", "needle")
    (projects / "locked").chmod(0)
    incomplete("T8 unreadable directory", search(["needle"], base_env(projects)), readable)


def run_command_block(stub_body, arguments="needle --all"):
    block = re.search(r"^```bash\n(.*?)^```", COMMAND_DOC.read_text(), re.DOTALL | re.MULTILINE).group(1)
    home = new_dir("home")
    stub = home / ".claude" / "scripts" / "search-claude.sh"
    stub.parent.mkdir(parents=True)
    stub.write_text("#!/bin/bash\n" + stub_body, encoding="utf-8")
    stub.chmod(0o755)
    env = base_env()
    env["HOME"] = str(home)
    env["ARGUMENTS"] = arguments
    return execute(["bash", "-c", block], env)


def test_t9_command_display():
    session_id = str(uuid.uuid4())
    record = f"1700000000|2026-01-01T10:00:00|/tmp/proj|{session_id}|session|first prompt|needle snippet"
    result = run_command_block(
        f"echo {shlex.quote(record)}\n"
        "echo 'warning: search incomplete STDERRMARKER' >&2\nexit 3\n")
    lines = (result.stdout + result.stderr).splitlines()
    numbered = [line for line in result.stdout.splitlines() if re.match(r"\d+\. ", line)]
    t("T9a: says the search is incomplete",
      any(line.startswith("Incomplete search:") for line in lines), describe(result))
    t("T9a: shows the result with a resume command",
      "Resume:" in result.stdout and f"claude --resume {session_id}" in result.stdout,
      describe(result))
    t("T9a: stderr text is not a numbered result",
      len(numbered) == 1 and not any(
          "STDERRMARKER" in line for line in lines
          if re.match(r"\s*(\d+\. |Session:|Prompt:|Match:|Resume:)", line)),
      describe(result))

    result = run_command_block("exit 3\n")
    out = result.stdout + result.stderr
    t("T9b: says the search did not finish", "did not finish" in out, describe(result))
    t("T9b: does not claim there are no matches", "No matches" not in out, describe(result))

    result = run_command_block("echo 'error: --days must be a positive integer' >&2\nexit 1\n")
    t("T9c: block exits 1", result.returncode == 1, describe(result))
    t("T9c: shows the script's error",
      "error: --days must be a positive integer" in result.stdout + result.stderr, describe(result))


def test_t9d_many_stderr_lines():
    stub = "".join(f"echo 'cannot read file{i}.jsonl' >&2\n" for i in range(1, 16))
    stub += "echo 'warning: search incomplete' >&2\nexit 3\n"
    result = run_command_block(stub)
    out_lines = result.stdout.splitlines()
    shown = [out for out in out_lines if "cannot read" in out]
    t("T9d: shows at most 10 non-summary stderr lines", len(shown) == 10, describe(result))
    t("T9d: counts the rest", "  ... and 5 more errors" in out_lines, describe(result))
    t("T9d: summary warning is still printed",
      any(out.strip() == WARNING for out in out_lines), describe(result))


def test_t9e_days_hint():
    run_result = run_command_block("exit 3\n", arguments="needle")
    t("T9e: 30-day hint shown without --all or --days",
      "Only the last 30 days were searched" in run_result.stdout, describe(run_result))
    run_result = run_command_block("exit 3\n", arguments="needle --days 7")
    t("T9e: --days run finishes with exit 0", run_result.returncode == 0, describe(run_result))
    t("T9e: --days run prints the did-not-finish text", "did not finish" in run_result.stdout,
      describe(run_result))
    t("T9e: 30-day hint not shown with --days",
      "Only the last 30 days were searched" not in run_result.stdout, describe(run_result))


def test_t10_tac_failure():
    projects = new_dir("t10")
    _, path = transcript(projects, "needle")
    env = base_env(projects, path_first=shim("tac", "echo 'tac: broken' >&2\nexit 2\n"))
    incomplete("T10 tac fails", search(["needle"], env))
    result, _ = run_worker(["needle"], path, env, have_tac="1")
    t("T10 worker: exit code is 1 when tac fails", result.returncode == 1, describe(result))


def test_t10b_vanished_after_failure():
    projects = new_dir("t10b")
    _, path = transcript(projects, "needle")
    tac_body = f"rm -f {shlex.quote(str(path))}\necho 'tac: broken' >&2\nexit 2\n"
    env = base_env(projects, path_first=shim("tac", tac_body))
    result, _ = run_worker(["needle"], path, env, have_tac="1")
    t("T10b worker: exit code is 0 when the file vanished during the scan",
      result.returncode == 0, describe(result))
    t("T10b worker: no error scanning message", "error scanning" not in result.stderr,
      describe(result))


def test_t10c_later_word_grep_failure():
    words = ["alphaword", "betaword"]
    projects = new_dir("t10c")
    _, path = transcript(projects, "alphaword betaword")
    grep = shutil.which("grep")
    env = base_env(projects, path_first=shim(
        "grep", 'for a in "$@"; do\n'
                '  if [ "$a" = betaword ]; then echo "grep: broken" >&2; exit 2; fi\n'
                'done\n'
                f'exec {shlex.quote(grep)} "$@"\n'))
    result, _ = run_worker(words, path, env, have_tac="1")
    t("T10c worker: exit code is 1 when a later word's grep fails", result.returncode == 1,
      describe(result))
    t("T10c worker: reports error scanning", "error scanning" in result.stderr, describe(result))

    _, gone = transcript(projects, "alphaword betaword")
    env = base_env(projects, path_first=shim(
        "grep", 'for a in "$@"; do\n'
                f'  if [ "$a" = betaword ]; then rm -f {shlex.quote(str(gone))}; exit 2; fi\n'
                'done\n'
                f'exec {shlex.quote(grep)} "$@"\n'))
    result, _ = run_worker(words, gone, env, have_tac="1")
    t("T10c vanished: exit code is 0 when the file vanished during a later grep",
      result.returncode == 0, describe(result))
    t("T10c vanished: no error scanning message", "error scanning" not in result.stderr,
      describe(result))


def test_t10d_first_stage_reverser_failure():
    projects = new_dir("t10d")
    tac = shutil.which("tac")

    def first_tac_fails(marker, extra=""):
        # The first tac call fails; later calls run the real tac.
        return shim("tac", f'if [ ! -e {shlex.quote(str(marker))} ]; then\n'
                           f'  touch {shlex.quote(str(marker))}\n'
                           f'{extra}'
                           '  echo "tac: broken" >&2\n'
                           '  exit 2\n'
                           'fi\n'
                           f'exec {shlex.quote(tac)} "$@"\n')

    _, path = transcript(projects, "needle")
    marker = new_dir("tac-fail") / "used"
    env = base_env(projects, path_first=first_tac_fails(marker))
    result, _ = run_worker(["needle"], path, env, have_tac="1")
    t("T10d worker: exit code is 1 when the first reverser fails", result.returncode == 1,
      describe(result))
    t("T10d worker: reports error scanning", "error scanning" in result.stderr, describe(result))

    _, gone = transcript(projects, "needle")
    marker = new_dir("tac-gone") / "used"
    env = base_env(projects, path_first=first_tac_fails(
        marker, extra=f'  rm -f {shlex.quote(str(gone))}\n'))
    result, _ = run_worker(["needle"], gone, env, have_tac="1")
    t("T10d vanished: exit code is 0 when the file vanished during the first reverser",
      result.returncode == 0, describe(result))
    t("T10d vanished: no error scanning message", "error scanning" not in result.stderr,
      describe(result))


def test_t10e_unreadable_worker():
    if os.geteuid() == 0:
        print("SKIP T10e: running as root, chmod 000 does not make files unreadable")
        return
    projects = new_dir("t10e")
    _, path = transcript(projects, "needle")
    path.chmod(0)
    result, _ = run_worker(["needle"], path, base_env(projects), have_tac="1")
    t("T10e worker: exit code is 1 for an unreadable file", result.returncode == 1,
      describe(result))
    t("T10e worker: reports cannot read", "cannot read" in result.stderr, describe(result))


def test_t11_early_stop():
    projects = new_dir("t11")
    session_id = str(uuid.uuid4())
    path = projects / f"{session_id}.jsonl"
    path.write_text(line("needle " + "x" * 150) * 30000, encoding="utf-8")

    def check(label, env):
        env["SEARCH_CLAUDE_LIMIT"] = "3"
        result = search(["needle"], env)
        t(f"T11 {label}: exit code is 0", result.returncode == 0, describe(result))
        t(f"T11 {label}: no warning", "warning" not in result.stderr.lower(), describe(result))
        t(f"T11 {label}: session is returned", session_id in result.stdout, describe(result))
        worker, _ = run_worker(["needle"], path, env, limit="3")
        t(f"T11 {label}: worker exits 0", worker.returncode == 0, describe(worker))

    if shutil.which("tac"):
        check("with tac", base_env(projects))
    else:
        print("SKIP T11 (tac part): no tac installed")

    if sys.platform != "darwin":
        print("SKIP T11 (tail -r part): not darwin")
        return
    tools = new_dir("tools")
    (tools / "jq").symlink_to(shutil.which("jq"))
    env = base_env(projects, path=f"{tools}:/usr/bin:/bin")
    if have_tac_flag(env) == "1":
        print("SKIP T11 (tail -r part): the system directories provide tac")
        return
    check("with tail -r", env)


for test in (test_t1_long_path, test_t2_xargs_failure, test_t3_worker_failure,
             test_t4_jq_failure, test_t5_nothing_in_window, test_t6_worker_contract,
             test_t7_braces, test_t8_unreadable, test_t9_command_display,
             test_t9d_many_stderr_lines, test_t9e_days_hint, test_t10_tac_failure,
             test_t10b_vanished_after_failure, test_t10c_later_word_grep_failure,
             test_t10d_first_stage_reverser_failure, test_t10e_unreadable_worker,
             test_t11_early_stop):
    try:
        test()
    except Exception as exc:  # one broken test must not hide the others
        t(test.__name__, False, f"{type(exc).__name__}: {exc}")

h.summarize_and_exit()
