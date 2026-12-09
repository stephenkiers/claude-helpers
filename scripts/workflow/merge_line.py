"""
Merge-line ticket allocation, wait and release.

Ticket lock primitives for the local merge queue: alloc.lock serializes ticket
bookkeeping, tickets/<n> files carry a flock while a PR is queued, and merge.lock
is held by whichever ticket is at the head of the line.

Functions take explicit state and lock paths so callers decide where state lives.
merge_queue.py keeps its own signatures and delegates here.

hold() is the context-manager entry point used by flow3 and the direct route. It keys
the line by an explicit repo path (state_dir_for), bounds only the wait when asked,
and releases the ticket and every fd on every exit.
"""

import contextlib
import fcntl
import json
import os
import re
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from .fsutil import atomic_write_text, read_json_object
from .git import abs_git_common_dir

POLL_SLEEP_INTERVAL = 1.0  # Poll for lower tickets and PR convergence once per second
HELD_ENV = "CLAUDE_MERGE_LINE_HELD"  # Set to the held state_dir while a process holds the line

# record_base_verified lowercases input before matching, so uppercase input is accepted and marker
# files are always lowercase. (git.py has its own _FULL_SHA_RE for pr_merge_squash.)
_SHA_RE = re.compile(r"[0-9a-f]{40}")


class LineTimeout(Exception):
    """The wait for the merge line exceeded max_wait_secs. The caller's ticket is already released."""

    def __init__(self, message: str, waited_secs: float, ahead: Dict[str, Any]) -> None:
        super().__init__(message)
        self.waited_secs = waited_secs
        self.ahead = ahead  # Metadata of the lowest live ticket below ours, or {}


class LineReentry(Exception):
    """hold() was entered on a state_dir this process already holds (nested entry)."""


class DuplicateTicket(RuntimeError):
    """A live ticket already names this PR, so acquire_ticket refuses a second entry. Subclasses RuntimeError."""

    def __init__(self, pr: int, ticket: int) -> None:
        super().__init__(f"PR {pr} already enqueued (ticket {ticket})")
        self.pr = pr
        self.ticket = ticket


@dataclass(frozen=True)
class Turn:
    """A held turn on the merge line."""
    state_dir: Path
    ticket: int


@dataclass
class Ticket:
    """Ticket metadata."""
    pr: int
    branch: str
    worktree: str
    enqueued_at: float


def state_dir_for(repo_path: Path) -> Path:
    """The merge-queue state dir for the repo at repo_path (never the process cwd). RuntimeError if not a git repo."""
    common = abs_git_common_dir(repo_path)
    if common is None:
        raise RuntimeError(f"not a git repository: {repo_path}")
    return common / "merge-queue"


def ensure_dirs(state_dir: Path) -> None:
    """Create state_dir and its tickets/, logs/, base-verified/, base-failed/ and results/ subdirs with mode 0700."""
    state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    for name in ("tickets", "logs", "base-verified", "base-failed", "results"):
        (state_dir / name).mkdir(mode=0o700, exist_ok=True)


def _reap(ticket_file: Path, dead: List[Dict[str, Any]]) -> None:
    """
    Under alloc.lock: read a dead ticket's metadata into dead, before the caller unlinks it.

    The callback is not run here. _run_on_reap runs it after alloc.lock is released. Unreadable JSON is {}.
    """
    try:
        dead.append(read_json_object(ticket_file) or {})
    except Exception:
        pass


def _run_on_reap(dead: List[Dict[str, Any]], on_reap: Optional[Callable[[Dict[str, Any]], None]]) -> None:
    """Call on_reap for each collected dead ticket, outside alloc.lock. Callback errors are ignored."""
    if on_reap is None:
        return
    for data in dead:
        try:
            on_reap(data)
        except Exception:
            pass


def acquire_ticket(
    state_dir: Path,
    alloc_lock_path: Path,
    pr: int,
    branch: str,
    worktree: str,
    *,
    metadata: Optional[Dict[str, Any]] = None,
    skip_dup_when_nonpositive: bool = False,
    on_reap: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Tuple[int, int]:
    """
    Acquire a ticket under alloc.lock.

    Returns (ticket_number, ticket_fd).

    Under alloc.lock:
    - List tickets/ and probe every lower ticket with LOCK_NB
    - Refuse if a live ticket already names the same PR (duplicate enqueue);
      skipped when skip_dup_when_nonpositive is set and pr <= 0
    - Compute n = max(live)+1 (or 1 if none)
    - Create tickets/<n:012d> with O_EXCL|O_CLOEXEC
    - Write ticket metadata (plus any extra metadata keys)
    - flock(LOCK_EX)
    - Release alloc.lock and return

    on_reap, when given, is called with each dead ticket's metadata before it is unlinked; it runs
    after alloc.lock is released.

    Raises DuplicateTicket (a RuntimeError) when a live ticket already names pr.
    """
    tickets_dir = state_dir / "tickets"
    dead: List[Dict[str, Any]] = []

    alloc_lock_fd = os.open(str(alloc_lock_path), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        # Acquire alloc.lock
        fcntl.flock(alloc_lock_fd, fcntl.LOCK_EX)

        # List existing tickets and probe
        live_tickets = []
        try:
            ticket_files = sorted([f for f in tickets_dir.iterdir() if f.is_file()])
            for ticket_file in ticket_files:
                # Validate ticket filename before int()-parsing
                if not ticket_file.name.isdigit():
                    continue
                try:
                    ticket_fd = os.open(str(ticket_file), os.O_RDONLY | os.O_CLOEXEC)
                    try:
                        # Try to acquire non-blocking lock; if it fails, ticket is live
                        fcntl.flock(ticket_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        # Ticket is dead, unlock and close
                        fcntl.flock(ticket_fd, fcntl.LOCK_UN)
                        _reap(ticket_file, dead)
                        ticket_file.unlink(missing_ok=True)
                    except BlockingIOError:
                        # Ticket is live
                        try:
                            live_tickets.append(int(ticket_file.name))
                        except ValueError:
                            # Shouldn't happen given the filename check above, but be safe
                            pass
                    finally:
                        os.close(ticket_fd)
                except OSError:
                    pass
        except OSError:
            pass

        # Check for duplicate PR
        if not (skip_dup_when_nonpositive and pr <= 0):
            for ticket_num in live_tickets:
                ticket_path = tickets_dir / f"{ticket_num:012d}"
                try:
                    with open(ticket_path) as f:
                        data = json.load(f)
                        if data.get("pr") == pr:
                            raise DuplicateTicket(pr, ticket_num)
                except (json.JSONDecodeError, OSError):
                    pass

        # Compute next ticket number
        next_num = (max(live_tickets) + 1) if live_tickets else 1

        # Create ticket file with O_EXCL
        ticket_path = tickets_dir / f"{next_num:012d}"
        ticket_fd = os.open(
            str(ticket_path),
            os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_CLOEXEC,
            0o600
        )
        try:
            # Write ticket metadata
            ticket_data: Dict[str, Any] = asdict(Ticket(pr=pr, branch=branch, worktree=worktree, enqueued_at=time.time()))
            if metadata:
                ticket_data.update(metadata)
            os.write(ticket_fd, json.dumps(ticket_data).encode())

            # flock(LOCK_EX) the ticket
            fcntl.flock(ticket_fd, fcntl.LOCK_EX)
        except BaseException:
            # Do not leave an empty, unlocked ticket behind or leak its fd
            os.close(ticket_fd)
            ticket_path.unlink(missing_ok=True)
            raise

        return next_num, ticket_fd

    finally:
        # Release alloc.lock
        try:
            fcntl.flock(alloc_lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(alloc_lock_fd)
        _run_on_reap(dead, on_reap)


def wait_turn(
    state_dir: Path,
    alloc_lock_path: Path,
    merge_lock_path: Path,
    ticket_num: int,
    *,
    max_wait_secs: Optional[float] = None,
    poll_secs: float = POLL_SLEEP_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    on_wait: Optional[Callable[[Dict[str, Any], float], None]] = None,
    on_reap: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> int:
    """
    Wait for our ticket's turn.

    Poll about once a second. Under alloc.lock, probe and unlink dead lower tickets.
    Once no live lower ticket remains, block on flock(merge.lock, LOCK_EX).

    poll_secs and sleep govern the poll interval on both paths.

    With max_wait_secs unset, this is the unbounded path: it polls with sleep(poll_secs) until
    no live lower ticket remains, then blocks on merge.lock and returns the merge_lock_fd.

    With max_wait_secs set, the wait polls merge.lock with LOCK_NB. On success it keeps
    that lock and returns the fd. Before each sleep it calls on_wait(ahead, waited). Once
    clock() - start >= max_wait_secs it closes merge.lock and raises LineTimeout. Any
    exception closes merge.lock before propagating, on both paths. The deadline bounds the wait only.
    """
    tickets_dir = state_dir / "tickets"

    # Open merge.lock (never unlink, O_CLOEXEC)
    merge_lock_fd = os.open(
        str(merge_lock_path),
        os.O_CREAT | os.O_RDWR | os.O_CLOEXEC,
        0o600
    )

    start = clock()
    try:
        while True:
            # Check for lower live tickets
            ahead: Dict[str, Any] = {}
            ahead_num = 0
            dead: List[Dict[str, Any]] = []
            alloc_lock_fd = os.open(str(alloc_lock_path), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(alloc_lock_fd, fcntl.LOCK_EX)

                has_lower_live = False
                try:
                    for ticket_file in sorted(tickets_dir.iterdir()):
                        if not ticket_file.is_file():
                            continue
                        # Validate ticket filename before int()-parsing
                        if not ticket_file.name.isdigit():
                            continue
                        try:
                            n = int(ticket_file.name)
                        except ValueError:
                            # Non-numeric filename; skip
                            continue
                        if n >= ticket_num:
                            continue

                        try:
                            fd = os.open(str(ticket_file), os.O_RDONLY | os.O_CLOEXEC)
                            try:
                                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                fcntl.flock(fd, fcntl.LOCK_UN)
                                _reap(ticket_file, dead)
                                ticket_file.unlink(missing_ok=True)
                            except BlockingIOError:
                                if not has_lower_live:
                                    # Sorted ascending, so the first live one is the lowest ahead of us
                                    ahead = read_json_object(ticket_file) or {}
                                    ahead_num = n
                                has_lower_live = True
                            finally:
                                os.close(fd)
                        except OSError:
                            pass
                except OSError:
                    pass

                if not has_lower_live:
                    # No lower live tickets; try to acquire merge.lock
                    try:
                        fcntl.flock(merge_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        pass
                    else:
                        if max_wait_secs is None:
                            # Unbounded path: drop the probe lock and block below
                            fcntl.flock(merge_lock_fd, fcntl.LOCK_UN)
                        # Release alloc.lock and go to the next step
                        fcntl.flock(alloc_lock_fd, fcntl.LOCK_UN)
                        break

                fcntl.flock(alloc_lock_fd, fcntl.LOCK_UN)
            except (OSError, BlockingIOError):
                pass
            finally:
                os.close(alloc_lock_fd)
                _run_on_reap(dead, on_reap)

            if max_wait_secs is None:
                sleep(poll_secs)
            else:
                waited = clock() - start
                if waited >= max_wait_secs:
                    raise LineTimeout(
                        f"timed out after {waited:.1f}s waiting for the merge line; "
                        f"ticket {ahead_num} ahead (PR {ahead.get('pr', '?')}, branch {ahead.get('branch', '?')})",
                        waited,
                        ahead,
                    )
                if on_wait is not None:
                    on_wait(ahead, waited)
                sleep(poll_secs)
    except BaseException:
        try:
            os.close(merge_lock_fd)
        except OSError:
            pass
        raise

    if max_wait_secs is not None:
        # Bounded path: keep the LOCK_NB merge lock we already hold
        return merge_lock_fd

    # Now block on merge.lock
    try:
        fcntl.flock(merge_lock_fd, fcntl.LOCK_EX)
    # BaseException, not OSError: close the merge.lock fd on KeyboardInterrupt or any other raise too, then re-raise (see test 13e).
    except BaseException:
        os.close(merge_lock_fd)
        raise
    return merge_lock_fd


def release_ticket(state_dir: Path, alloc_lock_path: Path, ticket_num: int, merge_lock_fd: int, ticket_fd: int = -1) -> None:
    """
    Release the ticket and merge.lock under alloc.lock.

    Unlink ticket, unlock merge.lock, close all held fds.

    M17: ticket_fd parameter ensures ticket fd is always closed in finally block.
    """
    tickets_dir = state_dir / "tickets"

    alloc_lock_fd = os.open(str(alloc_lock_path), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(alloc_lock_fd, fcntl.LOCK_EX)

        ticket_path = tickets_dir / f"{ticket_num:012d}"
        ticket_path.unlink(missing_ok=True)

        fcntl.flock(alloc_lock_fd, fcntl.LOCK_UN)
    finally:
        os.close(alloc_lock_fd)

    # M17: Close ticket_fd in finally to avoid leaking it
    try:
        # Guard against invalid fd (e.g., -1 from error path)
        if ticket_fd >= 0:
            try:
                fcntl.flock(ticket_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(ticket_fd)
            except OSError:
                pass
    finally:
        # Close merge_lock_fd
        if merge_lock_fd >= 0:
            try:
                fcntl.flock(merge_lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(merge_lock_fd)
            except OSError:
                pass


@contextlib.contextmanager
def hold(
    state_dir: Path,
    *,
    pr: int,
    branch: str,
    worktree: str,
    kind: str,
    flow: str = "",
    max_wait_secs: Optional[float] = None,
    poll_secs: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    on_wait: Optional[Callable[[Dict[str, Any], float], None]] = None,
    on_reap: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Iterator[Turn]:
    """
    Take a ticket, wait for the line, and yield a Turn while holding merge.lock.

    Raises:
        DuplicateTicket (a RuntimeError; a live ticket already exists for pr),
        LineTimeout (max_wait_secs elapsed while waiting),
        LineReentry (this process already holds the line on state_dir).
    max_wait_secs bounds only the wait; once the line is held there is no limit.
    On every exit the ticket, the ticket fd and the merge-lock fd are released. A release
    error is printed to stderr and never replaces an exception already propagating.

    Per process, not per thread: the re-entry guard is the process-global os.environ[HELD_ENV].
    hold() is single-thread-per-process; a second thread on the same line is refused with
    LineReentry, not queued. Child processes inherit the marker, so a child that calls hold()
    on the same state_dir is refused too.
    """
    marker = str(state_dir.resolve())
    if os.environ.get(HELD_ENV) == marker:
        raise LineReentry(f"already holding the merge line at {marker}; nested hold() would wait behind itself")

    ensure_dirs(state_dir)
    alloc_lock_path = state_dir / "alloc.lock"
    merge_lock_path = state_dir / "merge.lock"

    ticket_num = 0
    ticket_fd = -1
    merge_fd = -1
    try:
        ticket_num, ticket_fd = acquire_ticket(
            state_dir,
            alloc_lock_path,
            pr,
            branch,
            worktree,
            metadata={
                "kind": kind,
                "flow": flow,
                "pid": os.getpid(),
                "since": datetime.now(timezone.utc).isoformat(),
            },
            skip_dup_when_nonpositive=True,
            on_reap=on_reap,
        )
        # If wait_turn raises, it has already closed merge.lock; merge_fd stays -1 and the finally below releases the ticket.
        merge_fd = wait_turn(
            state_dir,
            alloc_lock_path,
            merge_lock_path,
            ticket_num,
            max_wait_secs=max_wait_secs,
            poll_secs=poll_secs,
            sleep=sleep,
            clock=clock,
            on_wait=on_wait,
            on_reap=on_reap,
        )

        prev_env = os.environ.get(HELD_ENV)
        os.environ[HELD_ENV] = marker
        try:
            yield Turn(state_dir=state_dir, ticket=ticket_num)
        finally:
            if prev_env is None:
                os.environ.pop(HELD_ENV, None)
            else:
                os.environ[HELD_ENV] = prev_env
    finally:
        if ticket_num:
            try:
                release_ticket(state_dir, alloc_lock_path, ticket_num, merge_fd, ticket_fd)
            except Exception as exc:
                print(f"merge_line: release error for ticket {ticket_num}: {exc}", file=sys.stderr)


def record_base_verified(state_dir: Path, sha: str, info: Dict[str, Any]) -> None:
    """
    Record that base sha was verified, as state_dir/base-verified/<sha>.

    The file is written atomically. The queue only checks that the file exists
    (scan_base and _phase_verify_base in merge_queue.py), so the content is free-form: the JSON of info plus 'by'.
    sha is lowercased first, so marker files are always lowercase.
    Raises ValueError unless sha is 40 hex characters.
    """
    sha = (sha or "").lower()
    if not _SHA_RE.fullmatch(sha):
        raise ValueError(f"base sha must be 40 hex characters, got {sha!r}")
    directory = state_dir / "base-verified"
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    payload = {**info, "by": f"pid:{os.getpid()}"}
    atomic_write_text(directory / sha, json.dumps(payload))


@dataclass(frozen=True)
class LinePosition:
    """Read-only view of where a PR stands in the merge line."""
    state: str  # 'not_in_line' | 'waiting' | 'first'
    ticket: int  # 0 when not in line
    ahead: int  # Number of live tickets with a lower number than ours
    ahead_tickets: List[Dict[str, Any]]  # Metadata of live lower tickets, ascending


def line_position(state_dir: Path, pr: int) -> LinePosition:
    """
    Report where pr stands in the line without changing any state.

    Read-only: never unlinks, creates or reaps a file, and never creates state_dir.
    Dead tickets (lockable, so no live holder) are ignored. OSError from opening alloc.lock propagates.
    """
    tickets_dir = state_dir / "tickets"
    not_in_line = LinePosition(state="not_in_line", ticket=0, ahead=0, ahead_tickets=[])
    if not tickets_dir.exists():
        return not_in_line

    alloc_lock_path = state_dir / "alloc.lock"
    if alloc_lock_path.exists():
        alloc_lock_fd = os.open(str(alloc_lock_path), os.O_RDWR | os.O_CLOEXEC)
    else:
        alloc_lock_fd = -1

    try:
        if alloc_lock_fd >= 0:
            fcntl.flock(alloc_lock_fd, fcntl.LOCK_EX)

        live: List[Tuple[int, Dict[str, Any]]] = []
        for ticket_file in sorted(tickets_dir.iterdir()):
            if not ticket_file.is_file() or not ticket_file.name.isdigit():
                continue
            try:
                n = int(ticket_file.name)
            except ValueError:
                continue
            try:
                fd = os.open(str(ticket_file), os.O_RDONLY | os.O_CLOEXEC)
            except FileNotFoundError:
                continue
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    # Held by a live ticket holder
                    live.append((n, read_json_object(ticket_file) or {}))
                else:
                    # Lockable: dead. Release the probe and leave the file alone.
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

        ours = [n for n, data in live if data.get("pr") == pr]
        if not ours:
            return not_in_line
        our_ticket = max(ours)
        ahead_tickets = [data for n, data in live if n < our_ticket]
        state = "first" if not ahead_tickets else "waiting"
        return LinePosition(
            state=state,
            ticket=our_ticket,
            ahead=len(ahead_tickets),
            ahead_tickets=ahead_tickets,
        )
    finally:
        if alloc_lock_fd >= 0:
            try:
                fcntl.flock(alloc_lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(alloc_lock_fd)


def format_position(pos: LinePosition) -> str:
    """Render a LinePosition as one status line."""
    if pos.state == "first":
        return "merge line: first in line"
    if pos.state == "waiting":
        nxt: Dict[str, Any] = pos.ahead_tickets[0] if pos.ahead_tickets else {}
        pr = nxt.get("pr")
        if isinstance(pr, int) and not isinstance(pr, bool) and pr > 0:
            label = f"PR #{pr}"
        else:
            kind = nxt.get("kind") or "queue"
            branch = nxt.get("branch") or "?"
            label = f"{kind} {branch}"
        return f"merge line: waiting, {pos.ahead} ahead (next: {label})"
    return "merge line: not in line yet"
