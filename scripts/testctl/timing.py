"""
Serial per-file test timing (#1285): run every test file on its own and record wall, child CPU, exit code and load,
then report which files wait (`waiting`) and which set the time of a parallel run (`floor`). See docs/testctl-time.md.

The output is an append-only TSV outside the target repo. Its columns, header fields and the two flag names are a
contract for later consumers. Each row is one write of a complete line, so a crash loses at most the last row; the
reader ignores a torn tail and a resumed run times that file again.

The report functions are pure functions of rows, cores and thresholds. Only rows with status `pass` count towards
totals, the top-20 share and the flags.
"""
import datetime as _dt
import hashlib
import json
import math
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from scripts.testctl import mutation

DEFAULT_GLOB = "tests/test_*.py"
DEFAULT_TIMEOUT = 600.0
TIMEOUT_EXIT = 124
INTERRUPT_EXIT = 130
TOP_N = 20
WAIT_MIN_GAP = 1.0  # seconds of wall that are not CPU
WAIT_MAX_RATIO = 0.5  # CPU as a share of wall

STATUSES = ("pass", "fail", "timeout")
COLUMNS = ("path", "status", "exit_code", "wall_s", "cpu_s", "load1", "started")
STARTED_FORMAT = "%Y-%m-%dT%H:%M:%SZ"  # the last column ends in Z, so a cut-off row never parses
HEADER_MARK = "# testctl-time "
_HEADER_RE = re.compile(r"# testctl-time v1 config=(?P<config>\S+) cmd=(?P<cmd>.*) glob=(?P<glob>.*) "
                        r"jobs=(?P<jobs>\S+) timeout=(?P<timeout>\S+) cores=(?P<cores>\S+) host=(?P<host>.*)")

CAVEAT = "totals are sums of per-file runs; each row pays the runner's start-up cost once"
LOAD_WARNING = "load above core count: floor flags may be false"


@dataclass(frozen=True)
class Row:
    path: str  # repo-relative
    status: str  # one of STATUSES
    exit_code: int
    wall_s: float
    cpu_s: float  # user + system, with waited-for descendants; a lower bound when status is "timeout"
    load1: float  # 1-minute load just before the start
    started: str  # UTC, STARTED_FORMAT


@dataclass
class Header:
    """The fields of the newest config header line, and every distinct config hash in the file, oldest first."""
    fields: Dict[str, str] = field(default_factory=dict)
    configs: List[str] = field(default_factory=list)


# -- the TSV ---------------------------------------------------------------------------------------------------


def config_hash(cmd: str, glob: str, jobs: int, timeout: float) -> str:
    """Identity of a run configuration; rows of different configurations are never mixed without --force."""
    text = json.dumps({"cmd": cmd, "glob": glob, "jobs": jobs, "timeout": float(timeout)}, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def header_line(cmd: str, glob: str, jobs: int, timeout: float, cores: int) -> str:
    """The config header line, without its newline. Line breaks and tabs inside a value become spaces."""
    line = "%sv1 config=%s cmd=%s glob=%s jobs=%d timeout=%g cores=%d host=%s" % (
        HEADER_MARK, config_hash(cmd, glob, jobs, timeout), cmd, glob, jobs, timeout, cores, socket.gethostname())
    return re.sub(r"[\t\r\n]", " ", line)


def _parse_row(line: str) -> Optional[Row]:
    parts = line.split("\t")
    if len(parts) != len(COLUMNS) or not parts[0] or parts[1] not in STATUSES:
        return None
    try:
        _dt.datetime.strptime(parts[6], STARTED_FORMAT)
        wall, cpu, load1 = (float(p) for p in parts[3:6])
        row = Row(parts[0], parts[1], int(parts[2]), wall, cpu, load1, parts[6])
    except ValueError:
        return None
    return row if all(math.isfinite(v) for v in (wall, cpu, load1)) else None


def read_tsv(path: Path) -> Tuple[Header, List[Row]]:
    """
    The header and the rows of an output file. A last line with no newline is a torn write and is ignored; any
    other malformed row is dropped with a warning. When a path has two rows, the newer one is kept.
    """
    text = path.read_bytes().decode("utf-8", "surrogateescape")
    header = Header()
    rows: Dict[str, Row] = {}
    for number, line in enumerate(text.split("\n")[:-1], 1):
        if line.startswith(HEADER_MARK):
            match = _HEADER_RE.fullmatch(line)
            if match:
                header.fields = match.groupdict()
                if match["config"] not in header.configs:
                    header.configs.append(match["config"])
                continue
        if not line or line == "\t".join(COLUMNS):
            continue
        row = _parse_row(line)
        if row is None:
            print("testctl time: %s:%d: malformed row ignored" % (path, number), file=sys.stderr)
            continue
        rows[row.path] = row
    return header, list(rows.values())


def _append(path: Path, text: str) -> None:
    """Append text in one write, first ending a torn last line so that text starts on a line of its own."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        if f.seek(0, os.SEEK_END) > 0:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                text = "\n" + text
        f.write(text.encode("utf-8", "surrogateescape"))
        f.flush()


def append_row(path: Path, row: Row, header: str) -> None:
    """Append row; a new or empty file gets `header` and the column line first, in the same write."""
    line = "\t".join((row.path, row.status, str(row.exit_code), "%.3f" % row.wall_s, "%.3f" % row.cpu_s,
                      "%.2f" % row.load1, row.started)) + "\n"
    if not path.exists() or path.stat().st_size == 0:
        line = header + "\n" + "\t".join(COLUMNS) + "\n" + line
    _append(path, line)


def default_out(repo: Path) -> Path:
    from scripts.workflow import repo_identity
    key = repo_identity.repo_key(repo) or repo.resolve().name
    return Path.home() / ".claude" / "testctl" / "time" / key / (time.strftime("%Y%m%dT%H%M%S") + ".tsv")


def check_out_outside(out: Path, repo: Path) -> bool:
    """False when out is repo or lies under it, symlinks and other spellings of the same directory included."""
    real, root = Path(os.path.realpath(out)), Path(os.path.realpath(repo))
    return not any(p == root or (p.exists() and p.samefile(root)) for p in (real, *real.parents))


# -- running one file --------------------------------------------------------------------------------------------


class _Interrupts:
    """
    Turns SIGINT, SIGTERM and SIGHUP into KeyboardInterrupt. While `hold` is set the signal is only remembered, so
    a child cannot be orphaned (it has its own session) between its start and the code that kills it.
    """

    def __init__(self) -> None:
        self.hold = False
        self.pending = False

    def handler(self, _signum: int, _frame: Any) -> None:
        if self.hold:
            self.pending = True
            return
        raise KeyboardInterrupt

    def release(self) -> None:
        self.hold = False
        if self.pending:
            self.pending = False
            raise KeyboardInterrupt

    @contextmanager
    def installed(self) -> Iterator[None]:
        previous: Dict[int, Any] = {}
        try:
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                if signal.getsignal(sig) is not signal.SIG_IGN:  # nohup and background jobs keep their ignore
                    previous[sig] = signal.signal(sig, self.handler)
            yield
        finally:
            for number, old in previous.items():
                signal.signal(number, old)


def _wait_rusage(proc: "subprocess.Popen[bytes]", deadline: Optional[float]) -> Optional[Tuple[int, float]]:
    """
    Reap proc by deadline (time.monotonic); (exit code, cpu seconds), or None on timeout. Copied from
    tests/run_all.py `_wait_rusage` (scripts/ must not import from tests/). wait4 gives the usage of this child and
    the descendants it waited for; a RUSAGE_CHILDREN delta would also count any other child reaped meanwhile.
    """
    while True:
        pid, status, usage = os.wait4(proc.pid, os.WNOHANG if deadline is not None else 0)
        if pid == proc.pid:
            proc.returncode = os.waitstatus_to_exitcode(status)
            return proc.returncode, usage.ru_utime + usage.ru_stime
        if deadline is not None and time.monotonic() >= deadline:
            return None
        time.sleep(0.02)


def _kill_group(proc: "subprocess.Popen[bytes]") -> float:
    """SIGKILL proc's process group and reap proc; its CPU seconds."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    reaped = _wait_rusage(proc, None)
    return reaped[1] if reaped else 0.0


def run_file(repo: Path, cmd_template: str, rel_path: str, timeout: float, env: Mapping[str, str],
             interrupts: Optional[_Interrupts] = None) -> Row:
    """
    Time one file in its own process group. A timeout kills the group and is a result, not an error. When an
    exception (an interrupt) ends the wait, the group is killed and reaped before it propagates.
    """
    interrupts = interrupts or _Interrupts()
    command = cmd_template.replace("{file}", shlex.quote(rel_path))
    load1 = os.getloadavg()[0]
    started = _dt.datetime.now(_dt.timezone.utc).strftime(STARTED_FORMAT)
    proc: Optional["subprocess.Popen[bytes]"] = None
    try:
        interrupts.hold = True
        begin = time.monotonic()
        proc = subprocess.Popen(["/bin/sh", "-c", command], cwd=str(repo), env=dict(env), start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        interrupts.release()
        reaped = _wait_rusage(proc, begin + timeout)
        wall = time.monotonic() - begin
        if reaped is None:
            return Row(rel_path, "timeout", TIMEOUT_EXIT, wall, _kill_group(proc), load1, started)
        code, cpu = reaped
        return Row(rel_path, "pass" if code == 0 else "fail", code, wall, cpu, load1, started)
    except BaseException:
        interrupts.hold = False
        if proc is not None and proc.returncode is None:
            _kill_group(proc)
        raise


# -- the report --------------------------------------------------------------------------------------------------


def passed(rows: Sequence[Row]) -> List[Row]:
    return [r for r in rows if r.status == "pass"]


def totals(rows: Sequence[Row]) -> Tuple[float, float]:
    """(wall, CPU) seconds summed over the passed rows."""
    ok = passed(rows)
    return sum(r.wall_s for r in ok), sum(r.cpu_s for r in ok)


def top_share(rows: Sequence[Row], n: int = TOP_N) -> Optional[float]:
    """The share of the passed wall held by the n slowest passed rows; None when there is no wall."""
    walls = sorted((r.wall_s for r in passed(rows)), reverse=True)
    total = sum(walls)
    return sum(walls[:n]) / total if total > 0 else None


def is_waiting(row: Row, min_gap: float = WAIT_MIN_GAP, max_ratio: float = WAIT_MAX_RATIO) -> bool:
    return row.wall_s - row.cpu_s >= min_gap and row.cpu_s <= max_ratio * row.wall_s


def floor_threshold(rows: Sequence[Row], cores: int) -> float:
    """Passed CPU divided by cores: the best time of a perfectly spread parallel run."""
    if cores < 1:
        raise ValueError("cores must be at least 1")
    return totals(rows)[1] / cores


def is_floor(row: Row, threshold: float) -> bool:
    return row.wall_s > threshold


def _section(title: str, lines: Sequence[str]) -> List[str]:
    return ["", "%s: %d" % (title, len(lines))] + ["  " + line for line in lines]


def render_report(header: Header, rows: Sequence[Row], cores: int) -> str:
    slowest = sorted(rows, key=lambda r: (-r.wall_s, r.path))
    ok = passed(slowest)
    wall, cpu = totals(rows)
    share = top_share(rows)
    threshold = floor_threshold(rows, cores)
    loads = [r.load1 for r in rows]
    out = []
    if header.fields.get("repo"):
        out.append("repo: %s" % header.fields["repo"])
    out.append("cmd: %s" % header.fields.get("cmd", "?"))
    out.append("files: %d timed, %d passed; cores %d; load1 %s" % (
        len(rows), len(ok), cores, "%.2f to %.2f" % (min(loads), max(loads)) if loads else "n/a"))
    if loads and max(loads) > cores:
        out.append(LOAD_WARNING)
    if len(header.configs) > 1:
        out.append("rows from %d configurations (--force)" % len(header.configs))
    out.append("total wall %.1fs, total CPU %.1fs" % (wall, cpu))
    out.append("%d slowest files: %s of the wall" % (TOP_N, "n/a" if share is None else "%.1f%%" % (share * 100)))
    out.append(CAVEAT)
    out += _section("floor (wall above %.1fs = total CPU / %d cores)" % (threshold, cores),
                    ["%s  wall %.1fs" % (r.path, r.wall_s) for r in ok if is_floor(r, threshold)])
    out += _section("waiting (wall far above CPU)",
                    ["%s  wall %.1fs, cpu %.1fs" % (r.path, r.wall_s, r.cpu_s) for r in ok if is_waiting(r)])
    out += _section("failed (not in the totals)",
                    ["%s  exit %d, wall %.1fs, cpu %.1fs" % (r.path, r.exit_code, r.wall_s, r.cpu_s)
                     for r in slowest if r.status == "fail"])
    out += _section("timed out (not in the totals)",
                    ["%s  wall %.1fs, cpu >= %.1fs (lower bound)" % (r.path, r.wall_s, r.cpu_s)
                     for r in slowest if r.status == "timeout"])
    return "\n".join(out)


# -- the run -----------------------------------------------------------------------------------------------------


class UsageError(Exception):
    """A bad argument, found before anything runs or is written."""


def discover(repo: Path, glob: str) -> List[str]:
    """Repo-relative paths of the regular files matching glob, sorted."""
    try:
        found = sorted({p.relative_to(repo).as_posix() for p in repo.glob(glob) if p.is_file()})
    except (ValueError, NotImplementedError) as exc:
        raise UsageError("bad --glob %r: %s" % (glob, exc))
    out = []
    for rel in found:
        if "\t" in rel or "\n" in rel:
            print("testctl time: skipped %r: a tab or newline in the path" % rel, file=sys.stderr)
        else:
            out.append(rel)
    return out


@contextmanager
def _queue_turn(repo: Path, enabled: bool) -> Iterator[Dict[str, str]]:
    """One low-priority check-queue turn for the whole run; yields the environment additions for the children."""
    if not enabled:
        yield {}
        return
    from scripts.workflow import check_queue
    with check_queue.slot(repo, label="testctl-time", priority=check_queue.PRIORITY_LOW) as held:
        if not held and check_queue.resolve_limit(repo).value > 0:
            print("testctl time: no check-queue turn; running unqueued", file=sys.stderr, flush=True)
        yield dict(held)


def run(repo: Path, cmd: Optional[str] = None, glob: str = DEFAULT_GLOB, jobs: int = 1,
        timeout: float = DEFAULT_TIMEOUT, cores: Optional[int] = None, out: Optional[Path] = None,
        force: bool = False, queue: bool = True) -> int:
    """
    Time the files and print the report. 0 when the run completed (failing files are results), 2 on a usage or
    output-file error, 130 when interrupted.
    """
    try:
        return _run(repo, cmd, glob, jobs, timeout, cores, out, force, queue)
    except (UsageError, OSError) as exc:
        print("testctl time: %s" % exc, file=sys.stderr)
        return 2


def _run(repo: Path, cmd: Optional[str], glob: str, jobs: int, timeout: float, cores: Optional[int],
         out: Optional[Path], force: bool, queue: bool) -> int:
    if jobs != 1:
        raise UsageError("--jobs above 1 is not supported in v1" if jobs > 1 else "--jobs must be 1")
    cmd = cmd if cmd is not None else shlex.quote(sys.executable) + " {file}"
    if "{file}" not in cmd:
        raise UsageError("--cmd must contain {file}")
    resolved_cores = cores if cores is not None else (os.cpu_count() or 0)
    if resolved_cores < 1:
        raise UsageError("--cores must be at least 1")
    if not timeout > 0:
        raise UsageError("--timeout must be above 0")
    if not repo.is_dir():
        raise UsageError("--repo is not a directory: %s" % repo)
    repo = repo.resolve()
    out = Path(os.path.abspath(out if out is not None else default_out(repo)))
    if not check_out_outside(out, repo):
        raise UsageError("--out must be outside --repo")

    files = discover(repo, glob)
    header = header_line(cmd, glob, jobs, timeout, resolved_cores)
    done: List[Row] = []
    if out.exists() and out.stat().st_size > 0:
        existing, done = read_tsv(out)
        if existing.fields.get("config") != config_hash(cmd, glob, jobs, timeout):
            if not force:
                raise UsageError("run configuration differs from %s; pass --force to continue it" % out)
            _append(out, header + "\n")
    timed = {r.path for r in done}
    todo = [f for f in files if f not in timed]

    print("%d files match %s" % (len(files), glob))
    if done:
        print("%d already timed, %d to run" % (len(files) - len(todo), len(todo)))
    resume = ["python3", "-m", "scripts.testctl", "time", "--repo", str(repo), "--cmd", cmd, "--glob", glob,
              "--timeout", "%g" % timeout, "--cores", str(resolved_cores), "--out", str(out)]
    resume_text = "resume with: " + shlex.join(resume + ([] if queue else ["--no-queue"]))
    print("output: %s" % out)
    print(resume_text)
    load1 = os.getloadavg()[0]
    print("load1 %.2f, cores %d" % (load1, resolved_cores), flush=True)
    if load1 > resolved_cores:
        print("testctl time: load is above the core count; wall times will be inflated", file=sys.stderr, flush=True)

    interrupts = _Interrupts()
    try:
        with interrupts.installed():
            if todo:
                with _queue_turn(repo, queue) as extra:
                    env = mutation.child_env(extra)
                    for rel in todo:
                        append_row(out, run_file(repo, cmd, rel, timeout, env, interrupts), header)
    except KeyboardInterrupt:
        print("testctl time: interrupted; %s" % resume_text, file=sys.stderr, flush=True)
        return INTERRUPT_EXIT

    final, rows = read_tsv(out) if out.exists() else (Header({"cmd": cmd}), [])
    final.fields["repo"] = str(repo)
    print("\n" + render_report(final, rows, resolved_cores))
    return 0
