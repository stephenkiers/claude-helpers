"""
Judges whether the test files a flow added are run by the repo's full suite, through `check.collect`: one run per
file, and exit 0 means the file is collected. Ship runs it, and it only informs: a result is shown, it never blocks a merge.
"""

import contextlib
import os
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, List, Literal, Optional, Sequence, Set, Tuple

from scripts.flow3.repoconfig import ConfigError, RepoConfig, fill_tests_command

Verdict = Literal["collected", "uncollected", "unknown"]
How = Literal["check.collect", "not configured", "no files"]

_SHOWN = 5
_LAST_LINE_MAX = 200
_TAIL_BYTES = 4096
_REAP_SECS = 5


@dataclass(frozen=True)
class FileVerdict:
    path: str
    verdict: Verdict
    detail: str


@dataclass(frozen=True)
class CollectResult:
    how: How
    command: Optional[str]
    files: Tuple[FileVerdict, ...]
    summary: str

    @property
    def uncollected(self) -> Tuple[str, ...]:
        return tuple(sorted({f.path for f in self.files if f.verdict == "uncollected"}))

    @property
    def unknown(self) -> Tuple[str, ...]:
        return tuple(sorted({f.path for f in self.files if f.verdict == "unknown"}))


def _normalise(path: str) -> Optional[str]:
    """A repo-relative POSIX path, or None when the path is empty, absolute or climbs out with '..'."""
    text = path.replace("\\", "/")
    if text.startswith("./"):
        text = text[2:]
    if not text:
        return None
    norm = PurePosixPath(text)
    if text.startswith("/") or norm.is_absolute() or ".." in norm.parts or str(norm) == ".":
        return None
    return str(norm)


def _judge_exit(code: int, last_line: str) -> Tuple[Verdict, str]:
    """The verdict for one check.collect exit code, and why."""
    if code == 0:
        return "collected", "exited 0"
    if code < 0:
        return "unknown", "killed by signal %d" % (-code)
    if code in (126, 127):
        return "unknown", "program not found or not executable (exit %d)" % code
    if code > 128:
        # The command runs under a shell, which reports a child killed by signal N as exit 128+N, so a run
        # that was killed (for example out of memory, 137) must not read as 'uncollected'.
        n = code - 128
        if n <= 64:
            return "unknown", "killed by signal %d (exit %d)" % (n, code)
        return "unknown", "exited %d, which is not a usable answer" % code
    detail = "exited %d" % code
    if last_line:
        detail += ": " + last_line
    return "uncollected", detail


def _list(items: Sequence[str]) -> str:
    shown = ", ".join(items[:_SHOWN])
    if len(items) > _SHOWN:
        shown += ", and %d more" % (len(items) - _SHOWN)
    return shown


def _summary(cmd: str, n: int, verdicts: Sequence[FileVerdict]) -> str:
    uncollected = [f for f in sorted(verdicts, key=lambda f: f.path) if f.verdict == "uncollected"]
    unknown = [f for f in sorted(verdicts, key=lambda f: f.path) if f.verdict == "unknown"]
    parts: List[str] = []
    if uncollected:
        parts.append("%d of %d test files this flow added are not run by the full suite (judged by the exit code of "
                     "check.collect `%s`): %s. If the output shows an error in the command itself, fix check.collect; "
                     "otherwise rename them or fix the runner's include pattern."
                     % (len(uncollected), n, cmd, _list(["%s (%s)" % (f.path, f.detail) for f in uncollected])))
    elif not unknown:
        parts.append("All %d test files this flow added are run by the full suite (judged by the exit code of "
                     "check.collect `%s`)." % (n, cmd))
    if unknown:
        parts.append("Could not tell for %d of %d test files: %s."
                     % (len(unknown), n, _list(["%s (%s)" % (f.path, f.detail) for f in unknown])))
    return " ".join(parts)


def _kill_group(proc: "subprocess.Popen[bytes]") -> None:
    """SIGKILL the child's process group, then reap the child with a bounded wait."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=_REAP_SECS)


def _last_line(sink: IO[bytes]) -> str:
    """The last non-empty line in the last 4 KB of the output file. pread leaves the offset the child shares alone."""
    fd = sink.fileno()
    size = os.fstat(fd).st_size
    start = max(0, size - _TAIL_BYTES)
    text = os.pread(fd, size - start, start).decode("utf-8", errors="replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:_LAST_LINE_MAX] if lines else ""


def _run_one(cmd: str, worktree: Path, limit: float) -> Tuple[Verdict, str]:
    """
    Run one filled check.collect command in the worktree and judge its exit code. Output goes to a file, and only
    the shell's own exit is waited for, so a background child that keeps the output open cannot change the verdict.
    Leftover background children are killed too, once the run is over.
    """
    with tempfile.TemporaryFile() as sink:
        try:
            proc = subprocess.Popen(cmd, shell=True, cwd=str(worktree), stdin=subprocess.DEVNULL, stdout=sink,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as e:
            return "unknown", "could not start: %s" % e
        timed_out = False
        try:
            try:
                proc.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                timed_out = True
        finally:
            # Always kill the group, because a background child can outlive the shell. The group id stays reserved
            # while it has members, so only an already empty group carries a very small pid-reuse race.
            _kill_group(proc)
        if timed_out:
            return "unknown", "timed out after %ds" % limit
        last_line = _last_line(sink)
    return _judge_exit(proc.returncode, last_line)


def run_collect(cfg: RepoConfig, worktree: Path, files: Sequence[str],
                timeout_secs: Optional[int] = None, deadline_secs: Optional[int] = None) -> CollectResult:
    """
    Judge each repo-relative test file by check.collect's exit code, one run per file, in the worktree.
    `timeout_secs` is the limit for one file's run. `deadline_secs`, when given, bounds the whole pass: a file not
    reached before it is judged unknown, and the summary says time ran out.
    """
    # Keep the original text of a path that cannot be normalised; it is reported as unknown below.
    keyed: Set[Tuple[str, Optional[str]]] = set()
    for f in files:
        norm = _normalise(f)
        keyed.add((norm if norm is not None else f, norm))
    entries = sorted(keyed, key=lambda e: e[0])
    n = len(entries)
    if n == 0:
        return CollectResult("no files", cfg.check_collect, (),
                             "Nothing to check: this flow added no test files.")

    if cfg.check_collect is None:
        verdicts = tuple(FileVerdict(path, "unknown", "check.collect is not set") for path, _ in entries)
        summary = ("Not checked: check.collect is not set, so the driver cannot tell whether the full suite runs "
                   "the %d test files this flow added." % n)
        return CollectResult("not configured", None, verdicts, summary)

    cmd_template = cfg.check_collect
    limit = timeout_secs if timeout_secs is not None else cfg.check_timeout_secs
    deadline = time.monotonic() + deadline_secs if deadline_secs is not None else None
    results: List[FileVerdict] = []
    out_of_time = 0
    for path, norm in entries:
        if norm is None:
            results.append(FileVerdict(path, "unknown", "not a path inside the worktree"))
            continue
        if not (worktree / norm).exists():
            results.append(FileVerdict(path, "unknown", "not found in the worktree"))
            continue
        file_limit: float = limit
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                results.append(FileVerdict(path, "unknown", "not reached: the time for the check ran out"))
                out_of_time += 1
                continue
            file_limit = min(limit, left)
        try:
            cmd = fill_tests_command(cmd_template, worktree, [norm])
        except ConfigError as e:
            results.append(FileVerdict(path, "unknown", str(e)))
            continue
        verdict, detail = _run_one(cmd, worktree, file_limit)
        results.append(FileVerdict(path, verdict, detail))

    verdicts_t = tuple(results)
    summary = _summary(cmd_template, n, verdicts_t)
    if out_of_time:
        summary = (summary + " " if summary else "") + (
            "Ran out of time after %ds: %d of %d test files were not checked, so they are unknown."
            % (deadline_secs or 0, out_of_time, n))
    return CollectResult("check.collect", cmd_template, verdicts_t, summary)


def uncollected_test_files(result: CollectResult) -> Tuple[str, ...]:
    """The sorted, de-duplicated repo-relative paths judged uncollected. Unknown paths are never included."""
    return result.uncollected
