"""
Run a repo's commands (install, check, hooks) and keep what is worth knowing about them. The exit code
is the fact; no model is asked whether a check passed.
"""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional, Union

from scripts.flow3 import agents, gitops, queue_score, record
from scripts.flow3.check_shape import lane_for
from scripts.flow3.paths import repo_dir
from scripts.flow3.state import FlowDir
from scripts.flow3.types import CheckRun
from scripts.workflow import check_queue
from scripts.workflow.fsutil import atomic_write_text, read_json_object

_INTERESTING = re.compile(r"FAIL|Error|error:|Traceback")
_MAX_LINE = 300
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
# A line that marks one failed test (bun, jest, vitest, pytest, unittest, cargo, TAP). This one only
# detects that such a line exists; heal._FAILED_TEST_LINES extracts the test names. A new runner format
# must be added to both.
FAILED_TEST = re.compile(
    r"^\s*(?:✗|✘|×|\(fail\)|FAILED\b|FAIL\b|ERROR:|not ok\b)|\.\.\. FAILED\s*$")
# A line that belongs to a failure's detail: an assertion, a compiler or lint error, a traceback.
_FAILURE_DETAIL = re.compile(
    r"^\s*(?:error(?:\[\w+\])?:|Expected:|Received:|AssertionError|Traceback \(most recent|E  \s|\d+:\d+\s+error\b)"
    r"|\berror TS\d+|panicked at")
_BEFORE, _AFTER = 14, 2
# What a tool prints when it cannot find a dependency. Each form needs the punctuation the tool puts around
# the words, because the words alone also appear in test titles: a suite that tests failure handling prints
# "command not found" and "Cannot find module" on the lines of its passing tests (#625).
_MISSING_DEP_LINE = re.compile(
    r"(?:ModuleNotFoundError|ImportError|python[\d.]*): No module named "
    r"|: command not found\s*$|^\s*zsh: command not found: \S"
    r"|Cannot find (?:module|package) ['\"]|ERR_MODULE_NOT_FOUND"
    r"|node_modules.*(?:not found|missing|no such)|(?:missing|no such).*node_modules",
    re.IGNORECASE)
# A line a runner prints for a test that passed. Whatever its title says, it reports no missing tool.
_PASSED_TEST = re.compile(r"^\s*(?:✓|✔|√|\(pass\)|PASS(?:ED)?\b|ok\b)")


# A line that names one lint or type finding: ruff's concise or full location (`path:line:col: CODE msg`,
# ` --> path:line:col`), an eslint unix-format line, shellcheck's `SCnnnn`, mypy's `path:line: error:` and
# TypeScript's `error TSnnnn`. A failed-test line (FAILED_TEST) names a failure too.
_NAMED_FINDING = re.compile(
    r"^\S+:\d+:\d+: (?:[A-Z]+\d+\b|.*\[(?:Error|Warning)/[\w/@-]+\]\s*$)|^\s*--> \S+:\d+:\d+|\bSC\d{4}\b"
    r"|^\S+:\d+(?::\d+)?: error:|\berror TS\d+")
# The values check.confirm_red takes: always re-run a red, never, or only a red whose output names nothing.
ConfirmRed = Union[bool, Literal["auto"]]
CONFIRM_RED_AUTO: Literal["auto"] = "auto"


def strip_ansi(text: str) -> str:
    """Text without terminal colour and cursor codes, which hide line starts from every pattern here."""
    return _ANSI.sub("", text)


def missing_dependency(output: str) -> bool:
    """
    True when a line of `output` is a tool saying it could not find a module, package or command.
    Lines that report a passed test never count. Pure: reads only the text given.
    """
    return any(_MISSING_DEP_LINE.search(ln) and not _PASSED_TEST.search(ln)
               for ln in strip_ansi(output).splitlines())


def names_its_failures(output: str) -> bool:
    """
    True when a line of `output` names a failure: a failed test, a lint finding or a type error. A red
    that names nothing (a crash, a bare traceback, an unexplained exit) is False. Lines that report a
    passed test never count, whatever they quote. Pure: reads only the text given.
    """
    return any((FAILED_TEST.search(ln) or _NAMED_FINDING.search(ln)) and not _PASSED_TEST.search(ln)
               for ln in strip_ansi(output).splitlines())


def should_confirm_red(setting: ConfirmRed, run_output: str, timed_out: bool) -> bool:
    """
    Whether a red check is re-run once before a fixer is called. `true` always and `false` never, as
    before; `auto` re-runs only a red whose output names no failure, since a named one is the fixer's
    work either way. A timed-out run is always re-run under `auto`: its partial output proves nothing.
    Pure.
    """
    if setting == CONFIRM_RED_AUTO:
        return timed_out or not names_its_failures(run_output)
    return setting is True


def rerun_after_idle_fixer(red_tree: str, tree_now: str, clean: bool, already_rerun: bool) -> bool:
    """
    Whether the check is run fresh after a fixer round instead of reusing the red recorded for the tree.
    True only when the worktree is clean, `tree_now` is known and is the very tree the red was measured on,
    and no fresh re-run of a red has been made yet in this check call. A fixer that read the failure and
    changed nothing is evidence the red may be flaky, and reusing the recorded red would never test that.
    Once per call, so a red that fails again is reused by later rounds. Pure.
    """
    return clean and bool(tree_now) and tree_now == red_tree and not already_rerun


def confirm_red(flow: FlowDir, setting: ConfirmRed, run: CheckRun, mode: str) -> bool:
    """
    `should_confirm_red` for a finished run, reading its whole output file. When `auto` skips the re-run,
    one journal line and a `heal` event with `confirm="skipped-named"` record it so skips can be counted.
    """
    try:
        output = Path(run.output_path).read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        output = run.trimmed
    if should_confirm_red(setting, output, run.timed_out):
        return True
    if setting == CONFIRM_RED_AUTO:
        flow.event("heal", cls="check-work", action="no confirm re-run: the output names its failures",
                   mode=mode, confirm="skipped-named")
        record.journal(flow, "Heal (check-work): no confirm re-run, the %s check's output names its failures" % mode)
    return False


# Modes that set up or tidy the tree and do not run the repo's check or tests. They are never queued.
UNQUEUED_MODES = ("install", "format")


def _forget_child(agents_dir: Path, proc: "subprocess.Popen[bytes]") -> None:
    """Called when the run ends or unwinds. A process still running has its group killed, and its record is
    forgotten only once it is reaped, so a record of a live process is never dropped."""
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    if proc.poll() is not None:
        agents.forget(agents_dir, proc.pid)


# A placeholder covers a command from before Popen until agents.record: if flow3 dies in between, the scratch sweep
# still sees the folder as busy. It lapses after the command's timeout plus this grace (scratch._commands_state).
PLACEHOLDER_GRACE_SECS = 60
PLACEHOLDER_NO_TIMEOUT_SECS = 3600  # the timeout a placeholder assumes when the command has none


def _write_placeholder(agents_dir: Path, timeout_secs: Optional[int]) -> Optional[Path]:
    """Write `pending-<owner pid>-<hex>.json` into agents_dir atomically and return its path, or None when it could
    not be written (the check goes on without it; nothing is logged)."""
    started_at = time.time()
    limit = timeout_secs if timeout_secs is not None else PLACEHOLDER_NO_TIMEOUT_SECS
    name = "%s%d-%s.json" % (agents.PLACEHOLDER_PREFIX, os.getpid(), os.urandom(8).hex())
    target = agents_dir / name
    tmp = agents_dir / (name + ".tmp")
    try:
        agents_dir.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"placeholder": True, "owner_pid": os.getpid(), "started_at": started_at,
                                   "timeout_secs": timeout_secs,
                                   "expires_at": started_at + limit + PLACEHOLDER_GRACE_SECS}))
        os.replace(str(tmp), str(target))
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        return None
    return target


def _drop_placeholder(path: Optional[Path]) -> None:
    """Delete a placeholder; a missing file or any other OSError is ignored."""
    if path is not None:
        with contextlib.suppress(OSError):
            path.unlink()


def run(command: str, cwd: Path, mode: str, timeout_secs: int, out_path: Path,
        env: Optional[Mapping[str, str]] = None,
        on_wait: Optional[check_queue.OnWait] = None,
        priority: int = check_queue.PRIORITY_NORMAL,
        on_start: Optional[Callable[[], None]] = None,
        agents_dir: Optional[Path] = None,
        flow: Optional[object] = None) -> CheckRun:
    """
    Run `command` through the shell in cwd, streaming stdout and stderr to out_path. The process runs
    in its own session; on timeout the whole group is killed. When the repo limits concurrent checks
    (check.max_concurrent) this waits for a turn first, and that wait counts toward neither the timeout
    nor the duration; it is returned as queue_wait_secs (0.0 when unqueued). install and format are not queued. The tree id is read once the turn is taken.
    The lane (check_shape.lane_for) is "short" for a static fast check and the ticket's spec-test runs, which wait
    in their own lane and never behind suite runs; it is returned as `lane`.
    on_wait may take (position, limit) or (position, limit, ahead); slot picks the form by arity.
    on_start, when given, is called once the turn is held and before the command starts, so a caller
    can sample the worktree at the moment the command begins rather than while it queued.
    agents_dir, when given, records the command's process in that registry while it runs, so a --commit after
    a dead driver can stop it (see agents.py). From just before the command starts until it is recorded, a
    `pending-*.json` placeholder in agents_dir marks the folder busy for the scratch sweep; it is deleted once the
    record is written, and in any case when the command ends.
    flow, when given, is the ticket's FlowDir: a queued check then carries the ticket's queue score
    (queue_score.inputs_for) and refreshes its priority while it waits (#1131). Without a flow the check is
    ticketless and orders as priority 30 plus its wait.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    queued = mode not in UNQUEUED_MODES
    lane = lane_for(mode, command) if queued else check_queue.LANE_MAIN
    score_kwargs: Dict[str, Any] = {}
    if queued and flow is not None:
        rec = queue_score.inputs_for(flow)
        score_kwargs = {"score": rec.as_record(), "refresh_priority": queue_score.refresher(rec)}
    turn = (check_queue.slot(cwd, label=mode, on_wait=on_wait, priority=priority, lane=lane, **score_kwargs)
            if queued else contextlib.nullcontext({}))
    asked = time.monotonic()
    with turn as held:
        queue_wait = time.monotonic() - asked if queued else 0.0
        try:
            tree = gitops.tree_id(cwd)
        except (gitops.GitError, OSError):
            tree = ""
        child_env = dict(os.environ)
        if env:
            child_env.update(env)
        child_env.update(held)
        if on_start is not None:
            on_start()
        timed_out = False
        start = time.monotonic()
        with open(str(out_path), "wb") as sink:
            placeholder = _write_placeholder(agents_dir, timeout_secs) if agents_dir is not None else None
            try:
                proc = subprocess.Popen(command, shell=True, cwd=str(cwd), stdin=subprocess.DEVNULL,
                                        stdout=sink, stderr=subprocess.STDOUT, env=child_env,
                                        start_new_session=True)
            except BaseException:
                _drop_placeholder(placeholder)
                raise
            try:
                if agents_dir is not None:
                    agents.record(agents_dir, proc.pid, role=mode, label=command[:80],
                                  timeout_secs=timeout_secs)
                    # record() never raises; a record that was not written keeps the placeholder until the end.
                    if agents.has_record(agents_dir, proc.pid):
                        _drop_placeholder(placeholder)
                if held:
                    check_queue.attach_child(held, proc.pid)
                try:
                    proc.wait(timeout=timeout_secs)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                    proc.wait()
            finally:
                _drop_placeholder(placeholder)
                if agents_dir is not None:
                    _forget_child(agents_dir, proc)
        duration = time.monotonic() - start
    code = proc.returncode if proc.returncode is not None else -1
    output = out_path.read_text(encoding="utf-8", errors="replace")
    return CheckRun(ok=(code == 0 and not timed_out), command=command, mode=mode, exit_code=code,
                    timed_out=timed_out, duration_secs=duration, tree=tree, output_path=str(out_path),
                    trimmed=trim(output), reused=False, queue_wait_secs=queue_wait, lane=lane)


def timing_fields(run: CheckRun) -> Dict[str, Union[float, str]]:
    """
    The run's command time and queue wait, in seconds rounded to 0.1, and the queue lane it waited in, as
    fields for the `check` event.
    """
    return {"duration_secs": round(run.duration_secs, 1), "queue_wait_secs": round(run.queue_wait_secs, 1),
            "lane": run.lane}


def _windows(lines: List[str], pattern: "re.Pattern[str]", upto: int, taken: List[bool], budget: int) -> int:
    """Mark each matching line below `upto`, with the lines around it, in `taken`. Returns matches left out."""
    used = sum(len(lines[i]) + 1 for i in range(upto) if taken[i])
    left_out = 0
    for i in range(upto):
        if not pattern.search(lines[i]):
            continue
        want = [j for j in range(max(0, i - _BEFORE), min(upto, i + _AFTER + 1)) if not taken[j]]
        cost = sum(len(lines[j]) + 1 for j in want)
        if used + cost > budget:
            left_out += 1
            continue
        for j in want:
            taken[j] = True
        used += cost
    return left_out


def trim(output: str, max_chars: int = 12000) -> str:
    """
    The part of an output worth showing a fixer or a human, within about max_chars, with a note of
    what was cut. Colour codes are removed first. When the output has failure blocks (a failed-test
    line, or failing that an assertion or a compiler error), those and the lines around them come
    first and the tail gets a quarter of the room. Otherwise the tail gets most of it, plus earlier lines that mention
    an error. Output within max_chars is returned whole, with no note; a longer one comes back as a note
    line, the picked failure blocks and the tail.
    """
    output = strip_ansi(output)
    if len(output) <= max_chars:
        return output
    lines = [ln if len(ln) <= _MAX_LINE else ln[:_MAX_LINE] + "..." for ln in output.splitlines()]
    focused = any(FAILED_TEST.search(ln) or _FAILURE_DETAIL.search(ln) for ln in lines)
    tail_budget = int(max_chars * (0.25 if focused else 0.6))
    used = 0
    start = len(lines)
    while start > 0 and used + len(lines[start - 1]) + 1 <= tail_budget:
        start -= 1
        used += len(lines[start]) + 1
    tail = lines[start:]
    head_budget = max_chars - used - 200
    taken = [False] * start
    left_out = 0
    if focused:
        # The blocks around failed-test lines are taken first: passing tests print errors of their own
        # (a rejected mock, a logged warning) that look like failure detail and would crowd them out.
        # Whatever room is left goes to other failure detail, since some runners print the detail far
        # from the line that names the failed test.
        left_out = _windows(lines, FAILED_TEST, start, taken, head_budget)
        more = _windows(lines, _FAILURE_DETAIL, start, taken, head_budget)
        if not any(FAILED_TEST.search(ln) for ln in lines):
            left_out += more
    else:
        used_head = 0
        for i in range(start):
            if _INTERESTING.search(lines[i]):
                if used_head + len(lines[i]) + 1 > head_budget:
                    break
                taken[i] = True
                used_head += len(lines[i]) + 1
    picked = sum(1 for t in taken if t)
    kept = picked + len(tail)
    note = "[output trimmed: kept %d of %d lines (%d %s plus the last %d)%s]" % (
        kept, len(lines), picked, "lines from failure blocks" if focused else "matching lines", len(tail),
        "; %d more failure lines did not fit, the full log has them" % left_out if left_out else "")
    parts = [note]
    prev = -1
    for i in range(start):
        if not taken[i]:
            continue
        if prev >= 0 and i != prev + 1:
            parts.append("[...]")
        parts.append(lines[i])
        prev = i
    parts.append("[... %d lines cut ...]" % (len(lines) - kept))
    parts += tail
    return "\n".join(parts) + "\n"


def _record_path(repo: str) -> Path:
    return repo_dir(repo) / "check-passes.json"


def _key(tree: str, command: str) -> str:
    return hashlib.sha256((tree + "\0" + command).encode("utf-8")).hexdigest()


def passed_before(repo: str, tree: str, command: str) -> bool:
    """True when this command already passed on this exact tree (the merge gate skips re-running it)."""
    if not tree:
        return False
    data = read_json_object(_record_path(repo)) or {}
    return _key(tree, command) in data


def satisfying_commands(mode: str, command: str, fast: str, full: str) -> List[str]:
    """
    The commands whose recorded pass on a tree satisfies a `mode` check running `command`, `command` first
    and without duplicates. A full pass proves more than a fast one, so a fast check running the configured
    fast command is also satisfied by the configured full command; nothing else is widened (a full check
    is only ever satisfied by itself, and a command other than the configured one for its mode by itself
    alone). Only passes are widened: a full red says nothing certain about fast. Pure.
    """
    wanted = [command]
    if mode == "fast" and command == fast and full and full not in wanted:
        wanted.append(full)
    return wanted


def pass_on_record(repo: str, tree: str, commands: List[str]) -> Optional[str]:
    """The first of `commands` with a recorded pass on this exact tree, else None. One read of the record."""
    if not tree:
        return None
    data = read_json_object(_record_path(repo)) or {}
    return next((c for c in commands if _key(tree, c) in data), None)


def record_pass(repo: str, tree: str, command: str) -> None:
    """Record a pass keyed by tree and command. Written atomically under a lock."""
    if not tree:
        return
    path = _record_path(repo)
    with open(str(path) + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data: Dict[str, Any] = read_json_object(path) or {}
        data[_key(tree, command)] = {"tree": tree, "command": command, "ts": time.time()}
        atomic_write_text(path, json.dumps(data, indent=1, sort_keys=True) + "\n")


# -- red results, kept per flow ----------------------------------------------------------------
#
# A pass is true of a tree for every flow in the repo. A red is kept per flow and dropped when a
# human resumes a stopped flow or a heal changes the environment, because a red can come from the
# machine and not from the tree.

def reds_path(flow_path: Path) -> Path:
    return flow_path / "check-reds.json"


def red_before(flow_path: Path, tree: str, command: str) -> Optional[Dict[str, Any]]:
    """The recorded failing result of this command on this exact tree in this flow, or None."""
    if not tree:
        return None
    row = (read_json_object(reds_path(flow_path)) or {}).get(_key(tree, command))
    if not isinstance(row, dict):
        return None
    # If the output file is recorded but unreadable, treat the red as absent and run the check fresh.
    out_path = str(row.get("output_path") or "")
    if out_path and not Path(out_path).exists():
        return None
    return row


def record_red(flow_path: Path, run: CheckRun) -> None:
    """Record a failing run keyed by its tree and command. The caller holds the flow's run lock."""
    if not run.tree:
        return
    path = reds_path(flow_path)
    data: Dict[str, Any] = read_json_object(path) or {}
    data[_key(run.tree, run.command)] = {"tree": run.tree, "command": run.command, "mode": run.mode,
                                         "exit_code": run.exit_code, "output_path": run.output_path,
                                         "ts": time.time()}
    atomic_write_text(path, json.dumps(data, indent=1, sort_keys=True) + "\n")


def clear_reds(flow_path: Path) -> None:
    """Forget this flow's recorded reds (the environment may have changed)."""
    try:
        reds_path(flow_path).unlink()
    except OSError:
        pass


def reused_red(row: Mapping[str, Any], mode: str) -> Optional[CheckRun]:
    """
    A CheckRun rebuilt from a recorded red, marked reused, or None when its output cannot be read: a
    red with no output would send a fixer in blind, so the caller runs the check fresh instead.
    """
    out_path = str(row.get("output_path") or "")
    if not out_path:
        return None
    try:
        output = Path(out_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return CheckRun(ok=False, command=str(row.get("command") or ""), mode=mode,
                    exit_code=int(row.get("exit_code") or 1), timed_out=False, duration_secs=0.0,
                    tree=str(row.get("tree") or ""), output_path=out_path, trimmed=trim(output), reused=True)
