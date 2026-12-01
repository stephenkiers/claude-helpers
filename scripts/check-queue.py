#!/usr/bin/env python3
"""Run a command in the per-repo check queue, or show the queue.

Usage:
  check-queue.py run [--max N] [--label TEXT] -- <command...>
  check-queue.py status [--all]

run     waits for a turn in the queue of the repo containing the current directory, then runs the
        command with CLAUDE_CHECK_QUEUE_HELD set and exits with the command's exit code. One command
        argument is run through the shell; several are executed directly. --max overrides the
        repo's limit. Without a limit (none configured) the command simply runs. Ctrl-C and SIGTERM
        remove the ticket and are passed on to the child.
status  lists what is running and waiting for this repo, or for every repo with --all.

Exit codes: the command's own for run (130 or 143 when stopped by a signal while waiting); 0 for
status; 2 for a usage error.
"""

import argparse
import os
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

    def on_wait(position: int, limit: int) -> None:
        print("check queue: waiting, position %d (limit %d)" % (position, limit), file=sys.stderr, flush=True)

    # Parse max_wait if provided
    max_wait: Optional[float] = None
    if args.max_wait is not None:
        try:
            max_wait = float(args.max_wait)
        except ValueError:
            print("check-queue.py run: --max-wait must be a number", file=sys.stderr)
            return 2

    try:
        with check_queue.slot(Path.cwd(), label=args.label or "", limit=args.max,
                             on_wait=on_wait, max_wait=max_wait) as extra:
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


def _status(args: argparse.Namespace) -> int:
    """Print the running and waiting tickets."""
    data = check_queue.status(None if args.all else Path.cwd())
    if not data:
        print("check queue: empty")
        return 0
    now = time.time()
    for key, groups in sorted(data.items()):
        print(key)
        for kind in ("running", "waiting"):
            for i, t in enumerate(groups[kind], 1):
                enq = t.get("enqueued")
                age = _age(now - enq) if isinstance(enq, (int, float)) else "?"
                where = "running" if kind == "running" else "waiting #%d" % i
                print("  %-12s pid %s  %s  %s  %s" % (where, t.get("pid"), age, t.get("label") or "-", t.get("cwd")))
    return 0


def main(argv: List[str]) -> int:
    """Parse the command line and dispatch."""
    parser = argparse.ArgumentParser(prog="check-queue.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--max", type=int, default=None)
    run.add_argument("--max-wait", type=str, default=None)
    run.add_argument("--label", default="")
    run.add_argument("command", nargs=argparse.REMAINDER)
    st = sub.add_parser("status")
    st.add_argument("--all", action="store_true")
    args = parser.parse_args(argv)
    return _run(args) if args.cmd == "run" else _status(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
