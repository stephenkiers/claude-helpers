"""
Merge-line ticket allocation, wait and release.

Ticket lock primitives for the local merge queue: alloc.lock serializes ticket
bookkeeping, tickets/<n> files carry a flock while a PR is queued, and merge.lock
is held by whichever ticket is at the head of the line.

Functions take explicit state and lock paths so callers decide where state lives.
merge_queue.py keeps its own signatures and delegates here.
"""

import fcntl
import json
import os
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Tuple

POLL_SLEEP_INTERVAL = 1.0  # Poll for lower tickets and PR convergence once per second


@dataclass
class Ticket:
    """Ticket metadata."""
    pr: int
    branch: str
    worktree: str
    enqueued_at: float


def acquire_ticket(state_dir: Path, alloc_lock_path: Path, pr: int, branch: str, worktree: str) -> Tuple[int, int]:
    """
    Acquire a ticket under alloc.lock.

    Returns (ticket_number, ticket_fd).

    Under alloc.lock:
    - List tickets/ and probe every lower ticket with LOCK_NB
    - Refuse if a live ticket already names the same PR (duplicate enqueue)
    - Compute n = max(live)+1 (or 1 if none)
    - Create tickets/<n:012d> with O_EXCL|O_CLOEXEC
    - Write ticket metadata
    - flock(LOCK_EX)
    - Release alloc.lock and return
    """
    tickets_dir = state_dir / "tickets"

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
        for ticket_num in live_tickets:
            ticket_path = tickets_dir / f"{ticket_num:012d}"
            try:
                with open(ticket_path) as f:
                    data = json.load(f)
                    if data.get("pr") == pr:
                        raise RuntimeError(f"PR {pr} already enqueued (ticket {ticket_num})")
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

        # Write ticket metadata
        ticket_data = Ticket(pr=pr, branch=branch, worktree=worktree, enqueued_at=time.time())
        metadata = json.dumps(asdict(ticket_data))
        os.write(ticket_fd, metadata.encode())

        # flock(LOCK_EX) the ticket
        fcntl.flock(ticket_fd, fcntl.LOCK_EX)

        return next_num, ticket_fd

    finally:
        # Release alloc.lock
        try:
            fcntl.flock(alloc_lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(alloc_lock_fd)


def wait_turn(state_dir: Path, alloc_lock_path: Path, merge_lock_path: Path, ticket_num: int) -> int:
    """
    Wait for our ticket's turn.

    Poll about once a second. Under alloc.lock, probe and unlink dead lower tickets.
    Once no live lower ticket remains, block on flock(merge.lock, LOCK_EX).

    Returns the merge_lock_fd.
    """
    tickets_dir = state_dir / "tickets"

    # Open merge.lock (never unlink, O_CLOEXEC)
    merge_lock_fd = os.open(
        str(merge_lock_path),
        os.O_CREAT | os.O_RDWR | os.O_CLOEXEC,
        0o600
    )

    while True:
        # Check for lower live tickets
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
                            ticket_file.unlink(missing_ok=True)
                        except BlockingIOError:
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
                    # Got it!
                    fcntl.flock(merge_lock_fd, fcntl.LOCK_UN)
                    # Release alloc.lock and go to blocking acquire
                    fcntl.flock(alloc_lock_fd, fcntl.LOCK_UN)
                    break
                except BlockingIOError:
                    pass

            fcntl.flock(alloc_lock_fd, fcntl.LOCK_UN)
        except (OSError, BlockingIOError):
            pass
        finally:
            os.close(alloc_lock_fd)

        time.sleep(POLL_SLEEP_INTERVAL)

    # Now block on merge.lock
    try:
        fcntl.flock(merge_lock_fd, fcntl.LOCK_EX)
    except OSError:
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
