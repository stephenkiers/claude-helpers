#!/usr/bin/env python3
"""Run a command in the per-repo check queue, or show the queue.

Usage:
  check-queue.py run [--priority {gate,low,normal}] [--max N] [--label TEXT] -- <command...>
  check-queue.py status [--all]
  check-queue.py limit [N]
  check-queue.py move <ticket> --to {front,up,down} [--enqueued T] [--cwd REPO]

run     waits for a turn in the queue of the repo containing the current directory, then runs the
        command with CLAUDE_CHECK_QUEUE_HELD set and exits with the command's exit code. One command
        argument is run through the shell; several are executed directly. --max overrides the
        repo's limit. Ctrl-C and SIGTERM remove the ticket and are passed on to the child.
status  lists what is running and waiting for this repo, or for every repo with --all.
limit   with no N, prints the effective concurrency limit for this repo and where it comes from.
        With N (an integer >= 0), writes check.max_concurrent=N into the repo's .repo.json and then
        prints the effective limit, so a value shadowed by env or flow.yaml is visible.

move    moves one waiting ticket (its file name, as shown by Tower) to the front or one place up or down the
        grant order, across the gate band. It never touches a running ticket, never removes one, and
        refuses a ticket that is gone, running or legacy. --enqueued guards against a reused file name.

The limit defaults to 1 when nothing is configured. Precedence, highest first: the CLAUDE_CHECK_MAX_CONCURRENT
environment variable, then check.max_concurrent in flow.yaml, then the repo's .repo.json, then the default of 1.
A limit of 0 is the opt-out: the queue is bypassed and the command runs at once.

Exit codes: the command's own for run (130 or 143 when stopped by a signal while waiting); 0 for
status and limit; 2 for a usage error, a refused move, or for limit when N is invalid, the repo has no origin remote,
or the existing .repo.json does not parse.
"""

import argparse
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.workflow import check_queue  # noqa: E402


def _run(args: argparse.Namespace) -> int:
    """Wait for a slot, run the command, and return its exit code."""
    command: List[str] = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        print("check-queue.py run: no command given", file=sys.stderr)
        return 2
    child: List[Optional["subprocess.Popen[bytes]"]] = [None]
    stopped: List[int] = []
    # Set while the child is being launched: a signal then is only recorded, never raised, so it
    # cannot land between Popen returning and child[0] being set and orphan the child. It is
    # forwarded once the child is known.
    launching: List[bool] = [False]

    def on_signal(signum: int, _frame: Any) -> None:
        stopped.append(signum)
        proc = child[0]
        if proc is not None and proc.poll() is None:
            try:
                proc.send_signal(signum)
            except OSError:
                pass
            return
        if launching[0]:
            return
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    # Parse max_wait if provided
    max_wait: Optional[float] = None
    if args.max_wait is not None:
        try:
            max_wait = float(args.max_wait)
        except ValueError:
            print("check-queue.py run: --max-wait must be a number", file=sys.stderr)
            return 2

    try:
        priority = check_queue.priority_from_name(args.priority)
    except ValueError as exc:
        print("check-queue.py run: %s" % exc, file=sys.stderr)
        return 2

    try:
        with check_queue.slot(Path.cwd(), label=args.label or "", limit=args.max,
                             max_wait=max_wait, priority=priority) as extra:
            env = dict(os.environ)
            env.update(extra)
            launching[0] = True
            try:
                proc = subprocess.Popen(command[0] if len(command) == 1 else command,
                                        shell=len(command) == 1, env=env)
                child[0] = proc
            finally:
                launching[0] = False
            check_queue.attach_child(extra, proc.pid)
            if stopped:  # a signal landed between the wait and the launch
                proc.send_signal(stopped[0])
            return proc.wait()
    except KeyboardInterrupt:
        return 128 + (stopped[0] if stopped else int(signal.SIGINT))


def _age(seconds: float) -> str:
    """A short human duration."""
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        return "%dh%02dm" % (seconds // 3600, seconds % 3600 // 60)
    if seconds >= 60:
        return "%dm%02ds" % (seconds // 60, seconds % 60)
    return "%ds" % seconds


def _limit(args: argparse.Namespace) -> int:
    """Show the effective limit, or write the per-repo limit when a value is given."""
    cwd = Path.cwd()
    if args.value is None:
        resolved = check_queue.resolve_limit(cwd)
        print("limit %d (from %s)" % (resolved.value, resolved.source))
        return 0
    if not re.fullmatch(r"[0-9]+", args.value, re.ASCII):
        print("check-queue.py limit: N must be an integer >= 0", file=sys.stderr)
        return 2
    n = int(args.value)
    try:
        path = check_queue.write_repo_limit(cwd, n)
    except ValueError as exc:
        print("check-queue.py limit: %s" % exc, file=sys.stderr)
        return 2
    print("wrote %s" % path)
    resolved = check_queue.resolve_limit(cwd)
    print("limit %d (from %s)" % (resolved.value, resolved.source))
    return 0


def _move(args: argparse.Namespace) -> int:
    """Move one waiting ticket and say where it went."""
    cwd = Path(args.cwd) if args.cwd else Path.cwd()
    key = check_queue.queue_key(cwd)
    if key is None:
        print("check-queue.py move: %s is not in a git repo" % cwd, file=sys.stderr)
        return 2
    enqueued: object = args.enqueued
    if enqueued is None:
        # No guard given: take the time from the ticket as it is now.
        for group in check_queue.status(cwd).get(key, {}).values():
            for t in group:
                if t.get("_file") == args.ticket:
                    enqueued = t.get("enqueued")
    try:
        res = check_queue.move(key, args.ticket, enqueued, args.to,
                               fallback_limit=check_queue.resolve_limit(cwd).value)
    except ValueError as exc:
        print("check-queue.py move: %s" % exc, file=sys.stderr)
        return 2
    if not res.ok:
        print("check-queue.py move: %s" % check_queue.MOVE_REASONS.get(res.reason, res.reason), file=sys.stderr)
        return 2
    crossed = " (crossed the gate band)" if res.crossed_band else ""
    print("moved %s from waiting #%s to waiting #%s%s" % (args.ticket, res.from_position, res.position, crossed))
    return 0


def _status(args: argparse.Namespace) -> int:
    """Print the running and waiting tickets."""
    data = check_queue.status(None if args.all else Path.cwd())
    if not data:
        print("check queue: empty")
        return 0
    now = time.time()
    if not check_queue.score_available():
        print("ordering: FIFO (score unavailable)")
    for key, groups in sorted(data.items()):
        first = (groups["running"] or groups["waiting"] or [{}])[0]
        repo = first.get("repo") or "-"
        print("%s  (%s)  %s lane" % (key, repo, check_queue.lane_of_key(key)))
        for kind in ("running", "waiting"):
            for i, t in enumerate(groups[kind], 1):
                enq = t.get("enqueued")
                age = _age(now - enq) if isinstance(enq, (int, float)) else "?"
                where = "running" if kind == "running" else "waiting #%d" % i
                lim = t.get("limit")
                lim_text = "limit %s (%s)" % (lim, t.get("limit_source") or "?") if lim is not None else "limit ?"
                label = str(t.get("label") or "-")
                if t.get("priority") == check_queue.PRIORITY_GATE:
                    label += " gate"
                if check_queue.is_moved(t):
                    label += " moved"
                if t.get("_file"):
                    label += " [%s]" % t["_file"]
                if kind == "waiting":
                    label += " score %d" % check_queue.ticket_total(t, now)
                print("  %-12s pid %s  %s  %s  %s  %s" % (where, t.get("pid"), age, lim_text,
                                                       label, t.get("cwd")))
    return 0


def main(argv: List[str]) -> int:
    """Parse the command line and dispatch."""
    parser = argparse.ArgumentParser(prog="check-queue.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--max", type=int, default=None)
    run.add_argument("--max-wait", type=str, default=None)
    run.add_argument("--label", default="")
    run.add_argument("--priority", choices=sorted(check_queue.PRIORITY_NAMES), default="normal")
    run.add_argument("command", nargs=argparse.REMAINDER)
    st = sub.add_parser("status")
    st.add_argument("--all", action="store_true")
    lim = sub.add_parser("limit")
    lim.add_argument("value", nargs="?", default=None)
    mv = sub.add_parser("move")
    mv.add_argument("ticket")
    mv.add_argument("--to", choices=list(check_queue.MOVE_TARGETS), required=True)
    mv.add_argument("--enqueued", type=float, default=None)
    mv.add_argument("--cwd", default=None)
    args = parser.parse_args(argv)
    if args.cmd == "move":
        return _move(args)
    if args.cmd == "run":
        return _run(args)
    if args.cmd == "limit":
        return _limit(args)
    return _status(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
