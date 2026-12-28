#!/usr/bin/env python3
"""
Tests for `python3 -m scripts.testctl time` (#1285): the pure report functions on synthetic rows, the TSV reader and
writer, the per-file runner with real children (loose bounds only), and the command on a temp fixture repo.
"""
import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
from _test_harness import Harness  # noqa: E402

from scripts.testctl import __main__ as cli  # noqa: E402
from scripts.testctl import mutation, timing  # noqa: E402

h = Harness("testctl_timing")
PY = shlex.quote(sys.executable)
WHEN = "2026-01-01T00:00:00Z"
HEADER = timing.header_line("run {file}", "tests/test_*.py", 1, 600, 4)


def row(path: str, wall: float, cpu: float, status: str = "pass", load1: float = 1.0) -> timing.Row:
    code = {"pass": 0, "fail": 1, "timeout": 124}[status]
    return timing.Row(path, status, code, wall, cpu, load1, WHEN)


def fixture(**files: str) -> Path:
    """A repo directory with tests/test_<name>.py for each keyword."""
    repo = Path(temp_dir(prefix="testctl-time-repo-"))
    (repo / "tests").mkdir()
    for name, text in files.items():
        (repo / "tests" / ("test_%s.py" % name)).write_text(text)
    return repo


def out_path() -> Path:
    return Path(temp_dir(prefix="testctl-time-out-")) / "out.tsv"


def call(*argv: Any) -> Tuple[int, str, str]:
    """The `time` command in-process: (exit code, stdout, stderr)."""
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = cli.main(["time"] + [str(a) for a in argv])
    return code, stdout.getvalue(), stderr.getvalue()


def timed(code: str, timeout: float = 60) -> timing.Row:
    """run_file on a Python file holding `code`."""
    return timing.run_file(fixture(x=code), PY + " {file}", "tests/test_x.py", timeout, mutation.child_env())


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for(condition: Any, seconds: float = 20) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return bool(condition())


def test_flags() -> None:
    rows = [row("a", 10, 8), row("b", 4.0, 4), row("c", 3, 2), row("d", 2, 2)]
    threshold = timing.floor_threshold(rows, 4)
    h.test_result("floor threshold is passed CPU over cores", threshold == 4.0, str(threshold))
    flagged = [r.path for r in rows if timing.is_floor(r, threshold)]
    h.test_result("a wall equal to the threshold is not a floor file", flagged == ["a"], str(flagged))
    cases = {(3.0, 1.5): True, (1.5, 0.5): True, (0.05, 0.04): False, (1.9, 0.95): False, (2.0, 5.0): False}
    got = {k: timing.is_waiting(row("x", *k)) for k in cases}
    h.test_result("waiting needs a 1s gap and CPU at most half the wall", got == cases, str(got))
    try:
        timing.floor_threshold(rows, 0)
        raised = False
    except ValueError:
        raised = True
    h.test_result("zero cores is a ValueError", raised)


def test_totals_use_passed_rows_only() -> None:
    rows = [row("f%02d" % i, i, i / 2) for i in range(1, 26)]
    share = timing.top_share(rows, 20)
    h.test_result("top share of walls 1..25", share is not None and abs(share - 310 / 325) < 1e-9, str(share))
    for status in ("timeout", "fail"):
        more = rows + [row("z", 600, 1, status)]
        same = timing.totals(more) == timing.totals(rows) and timing.top_share(more) == timing.top_share(rows)
        h.test_result("a %s row changes no total" % status, same)


def test_report() -> None:
    bad = [row("slow", 600, 1.5, "timeout", load1=9.0), row("broken", 2, 1, "fail")]
    for name, rows in (("no rows", []), ("no passed rows", bad)):
        text = timing.render_report(timing.Header(), rows, 4)
        h.test_result("report on %s has an n/a share and the caveat" % name,
                      "n/a of the wall" in text and timing.CAVEAT in text, text)
    text = timing.render_report(timing.Header(), bad, 4)
    h.test_result("timed-out CPU is shown as a lower bound", "cpu >= 1.5s (lower bound)" in text, text)
    h.test_result("load above the cores is called out", timing.LOAD_WARNING in text, text)
    quiet = timing.render_report(timing.Header(), bad, 9)
    h.test_result("load equal to the cores is not", timing.LOAD_WARNING not in quiet, quiet)


def test_tsv_torn_tail() -> None:
    out = out_path()
    timing.append_row(out, row("a", 1, 1), HEADER)
    timing.append_row(out, row("b", 2, 1), HEADER)
    whole = out.read_bytes()
    results = []
    for cut in range(1, len(whole.splitlines(keepends=True)[-1])):
        out.write_bytes(whole[:-cut])
        torn = timing.read_tsv(out)[1]
        with contextlib.redirect_stderr(io.StringIO()):
            timing.append_row(out, row("c", 3, 1), HEADER)
            after = [r.path for r in timing.read_tsv(out)[1]]
        # Only the newline is missing at cut 1: once ended, that row is complete and true.
        results.append([r.path for r in torn] == ["a"] and after == (["a", "b", "c"] if cut == 1 else ["a", "c"]))
    h.test_result("a row torn at any byte is ignored, and the next row is readable", bool(results) and all(results),
                  str(results))


def test_resume() -> None:
    repo, out = fixture(a="", b=""), out_path()
    cmd = "touch %s/$(basename {file})" % shlex.quote(str(out.parent))
    base = ["--repo", repo, "--cmd", cmd, "--out", out, "--no-queue"]
    header = timing.header_line(cmd, timing.DEFAULT_GLOB, 1, 600, 4)
    timing.append_row(out, row("tests/test_a.py", 1, 1, "fail"), header)
    with open(out, "a") as f:
        f.write("tests/test_b.py\tpass\t0\t1.0")
    code, stdout, stderr = call(*base)
    h.test_result("resume exits 0 and counts what is left", code == 0 and "1 already timed, 1 to run" in stdout,
                  stdout + stderr)
    h.test_result("a listed file is not run again, a torn one is",
                  not (out.parent / "test_a.py").exists() and (out.parent / "test_b.py").exists())

    before = out.read_bytes()
    code, _, stderr = call(*base, "--timeout", 5)
    h.test_result("another configuration is refused and the file is left alone",
                  code == 2 and "run configuration differs" in stderr and out.read_bytes() == before, stderr)
    (repo / "tests" / "test_c.py").write_text("")
    code, stdout, _ = call(*base, "--timeout", 5, "--force")
    paths = [r.path for r in timing.read_tsv(out)[1]]
    h.test_result("--force continues the file", code == 0 and "tests/test_c.py" in paths, str(paths))
    h.test_result("the report names the mix", "rows from 2 configurations (--force)" in stdout, stdout)
    h.test_result("a forced file resumes without --force", call(*base, "--timeout", 5)[0] == 0)


def test_cpu_accounting() -> None:
    r = timed("import time; time.sleep(1)")
    h.test_result("a sleep is wall, not CPU", r.status == "pass" and r.wall_s >= 1.0 and r.cpu_s < 0.3, str(r))
    burn = "import time\nwhile time.process_time() < 0.3: pass\n"
    r = timed(burn)
    h.test_result("a busy loop is CPU", r.cpu_s >= 0.25, str(r))
    r = timed("import os\nwhile os.times().system < 0.3: os.stat('.')\n")
    h.test_result("system time counts", r.cpu_s >= 0.3, str(r))
    r = timed("import subprocess, sys\nsubprocess.run([sys.executable, '-c', %r])\n" % burn)
    h.test_result("a waited-for grandchild's CPU counts", r.cpu_s >= 0.25, str(r))
    r = timed("raise SystemExit(3)")
    h.test_result("a non-zero exit is a fail row", (r.status, r.exit_code) == ("fail", 3), str(r))


def test_timeout_kills_the_group() -> None:
    out = out_path()
    pid_file = out.parent / "pid"
    hang = ("import subprocess, time\np = subprocess.Popen(['sleep', '30'])\n"
            "open(%r, 'w').write(str(p.pid))\ntime.sleep(30)\n" % str(pid_file))
    begin = time.monotonic()
    code, stdout, _ = call("--repo", fixture(a=hang, b=""), "--timeout", 2, "--out", out, "--no-queue")
    took = time.monotonic() - begin
    got = [(r.path, r.status, r.exit_code) for r in timing.read_tsv(out)[1]]
    h.test_result("a timeout is a row and the next file still runs",
                  code == 0 and got[0] == ("tests/test_a.py", "timeout", 124) and len(got) == 2, str(got))
    h.test_result("the hung file was not waited out", took < 25, "%.1fs" % took)
    grandchild = int(pid_file.read_text())
    h.test_result("its grandchild is killed", wait_for(lambda: not alive(grandchild), 5))


def test_sigterm_kills_the_child_and_writes_no_row() -> None:
    out = out_path()
    pid_file = out.parent / "pid"
    hang = ("import os, time\nopen(%r, 'w').write(str(os.getpid()) + '\\n')\ntime.sleep(60)\n" % str(pid_file))
    argv = [sys.executable, "-m", "scripts.testctl", "time", "--repo", str(fixture(a="", b=hang)), "--out", str(out),
            "--no-queue"]
    proc = subprocess.Popen(argv, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    started = wait_for(lambda: pid_file.exists() and pid_file.read_text().endswith("\n"))
    proc.send_signal(signal.SIGTERM)
    _, stderr = proc.communicate(timeout=30)
    h.test_result("SIGTERM exits 130 with the resume command",
                  started and proc.returncode == 130 and "resume with: " in stderr and str(out) in stderr, stderr)
    child = int(pid_file.read_text())
    h.test_result("the running child is killed", wait_for(lambda: not alive(child), 5))
    paths = [r.path for r in timing.read_tsv(out)[1]]
    h.test_result("only the finished file has a row", paths == ["tests/test_a.py"], str(paths))


def test_usage_errors_write_nothing() -> None:
    repo, out = fixture(a=""), out_path()
    cases: List[Tuple[List[Any], str]] = [
        (["--jobs", 2], "--jobs above 1 is not supported"),
        (["--cmd", "python3 x.py"], "--cmd must contain {file}"),
        (["--cores", 0], "--cores must be at least 1"),
        (["--timeout", 0], "--timeout must be above 0"),
        (["--glob", "/abs/*.py"], "bad --glob"),
    ]
    for extra, message in cases:
        code, _, stderr = call("--repo", repo, "--out", out, "--no-queue", *extra)
        h.test_result("%s is refused" % extra[0], code == 2 and message in stderr and not out.exists(), stderr)
    link = out.parent / "link"
    link.symlink_to(repo)
    for inside in (repo / "sub" / "out.tsv", link / "out.tsv"):
        code, _, stderr = call("--repo", repo, "--out", inside, "--no-queue")
        h.test_result("--out %s is refused" % inside.parent.name,
                      code == 2 and "--out must be outside --repo" in stderr and not inside.exists(), stderr)


def test_run_leaves_the_repo_alone() -> None:
    probe = ("import os, helper\nassert os.environ['PYTHONDONTWRITEBYTECODE'] == '1'\n"
             "assert 'CLAUDE_TESTS_ISOLATED' not in os.environ\n")
    repo = fixture(a=probe, b="", c="")
    (repo / "tests" / "helper.py").write_text("")
    (repo / "tests" / "test_tab\there.py").write_text("")
    before = sorted(str(p) for p in repo.rglob("*"))
    code, stdout, stderr = call("--repo", repo, "--no-queue")
    h.test_result("the file count is printed", code == 0 and "3 files match tests/test_*.py" in stdout, stdout)
    h.test_result("a path with a tab is skipped with a warning", "a tab or newline in the path" in stderr, stderr)
    outputs = list((Path.home() / ".claude" / "testctl" / "time").rglob("*.tsv"))
    h.test_result("the default output is under HOME", len(outputs) == 1, str(outputs))
    h.test_result("it starts with the config header",
                  outputs[0].read_text().startswith("# testctl-time v1 config="))
    rows = timing.read_tsv(outputs[0])[1]
    h.test_result("every child had the suite environment", [r.status for r in rows] == ["pass"] * 3, str(rows))
    h.test_result("nothing was written into the repo", sorted(str(p) for p in repo.rglob("*")) == before)


@contextlib.contextmanager
def swapped_env(**values: Optional[str]) -> Any:
    """Set (or, for None, drop) environment variables for a with block."""
    saved = dict(os.environ)
    try:
        for key, value in values.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def test_queue_turn() -> None:
    repo = fixture(a="import os\nassert os.environ.get('CLAUDE_CHECK_QUEUE_HELD')\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    queue_dir = Path(temp_dir(prefix="testctl-time-queue-"))
    with swapped_env(CLAUDE_CHECK_QUEUE_DIR=str(queue_dir), CLAUDE_CHECK_MAX_CONCURRENT="1",
                     CLAUDE_CHECK_QUEUE_HELD=None):
        off, on = out_path(), out_path()
        call("--repo", repo, "--out", off, "--no-queue")
        h.test_result("--no-queue holds no turn and writes no queue state",
                      timing.read_tsv(off)[1][0].status == "fail" and not list(queue_dir.iterdir()))
        call("--repo", repo, "--out", on)
        h.test_result("by default the children run inside a held turn", timing.read_tsv(on)[1][0].status == "pass")
        tickets = list(queue_dir.rglob("*.json"))
        h.test_result("the turn is released at the end", list(queue_dir.iterdir()) != [] and not tickets, str(tickets))


for test in (test_flags, test_totals_use_passed_rows_only, test_report, test_tsv_torn_tail, test_resume,
             test_cpu_accounting, test_timeout_kills_the_group, test_sigterm_kills_the_child_and_writes_no_row,
             test_usage_errors_write_nothing, test_run_leaves_the_repo_alone, test_queue_turn):
    test()
h.summarize_and_exit()
