"""
`flow3 recheck ISSUE`: run a stopped flow's fast check again, and record the result on the stop (#1398).

A stop that a fix made by hand (or a flaky check) may already be cleared. Recheck answers that question
without resuming: under the flow's run lock it runs the repo's `check.fast` in the flow's worktree, through
the same per-repo check queue every flow3 check waits in, and records the result in the flow's working data
under "recheck". It makes no model call, never resumes the flow, and never changes its status or stop class.

The inbox shows the result on the stop's card only while it belongs to that stop: the record carries the
time of the stop it was run against (`stop_at`), and a later stop makes it stale. The card then reads
"passes now, ready to resume" or "still failing" with the first errors of the output.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from scripts.flow3 import checks, gitops, record, repoconfig
from scripts.flow3.state import FlowDir
from scripts.workflow.fsutil import LockHeld, nonblocking_flock

DATA_KEY = "recheck"
RUNNING_KEY = "recheck_running"
MODE = "fast"
FIRST_ERRORS = 5
LINE_CHARS = 300
PASSES = "passes now, ready to resume"
CHANGED = "passed, but the worktree has changed since; recheck again"
FAILS = "still failing"

# A line that reports a failure, in the shapes the common tools print (ruff, mypy, tsc, pytest, vitest, our runner).
_ERROR_RE = re.compile(r"(\berror\b|\bfail(ed|ure|s)?\b|✗|✘|\bFAIL\b|Traceback|\bE\d{3}\b)", re.IGNORECASE)
# ...but not a summary that says nothing failed.
_ZERO_RE = re.compile(r"\b0 (failed|errors?|failures)\b", re.IGNORECASE)

LoadConfig = Callable[[Path], Any]
Runner = Callable[..., checks.CheckRun]


class RecheckRefused(Exception):
    """The flow cannot be rechecked now: printed as one line, exit 1."""


class RecheckBusy(Exception):
    """Another process holds the flow's run lock (a driver, a resume, another recheck)."""


def first_errors(output: str, limit: int = FIRST_ERRORS) -> List[str]:
    """The first `limit` lines of `output` that report a failure; when none does, its last `limit` lines.

    Colour codes are stripped and each line is cut to LINE_CHARS. Blank lines are never returned."""
    lines = [ln.rstrip() for ln in checks.strip_ansi(output).splitlines() if ln.strip()]
    hits = [ln for ln in lines if _ERROR_RE.search(ln) and not _ZERO_RE.search(ln)]
    picked = hits[:limit] if hits else lines[-limit:]
    return [ln if len(ln) <= LINE_CHARS else ln[:LINE_CHARS - 1] + "…" for ln in picked]


def _stop_at(flow: FlowDir) -> str:
    """The time of the flow's latest stop event; '' when none is recorded."""
    try:
        events = flow.events()
    except ValueError:
        return ""
    for ev in reversed(events):
        if ev.get("kind") == "stop":
            return str(ev.get("ts") or "")
    return ""


def current(flow: FlowDir, stop_at: str) -> Optional[Dict[str, Any]]:
    """The recorded recheck when it was run against the stop dated `stop_at`; None otherwise.

    Read-only. A record from an earlier stop (or with no date when the stop has one) is not returned."""
    rec = flow.data(DATA_KEY)
    if not rec or "ok" not in rec:
        return None
    if str(rec.get("stop_at") or "") != (stop_at or ""):
        return None
    seen = str(rec.get("fingerprint") or "")
    # Only a pass is re-checked: it is the one result that invites a resume.
    if rec.get("ok") and seen and fingerprint(str(flow.get("worktree") or "")) != seen:
        return dict(rec, changed=True)
    return rec


def fingerprint(worktree: str) -> str:
    """The worktree's fingerprint (HEAD, edits and untracked files); "" when there is none or git cannot say."""
    if not worktree or not Path(worktree).is_dir():
        return ""
    try:
        return gitops.worktree_fingerprint(Path(worktree))
    except (gitops.GitError, OSError):
        return ""


def running_marked(flow: FlowDir) -> bool:
    """True when a recheck marked itself as running. A killed one leaves the mark, so also check the run lock."""
    return bool(flow.data(RUNNING_KEY).get("at"))


def run(flow: FlowDir, load_config: Optional[LoadConfig] = None, runner: Optional[Runner] = None,
        now: Optional[Callable[[], datetime]] = None) -> Dict[str, Any]:
    """Run the fast check for a stopped flow and record it. Returns the record.

    Raises RecheckRefused when the flow is not stopped or has no worktree, and RecheckBusy when the run lock is
    held. The status is read again under the lock, so a resume cannot slip in between. A check that fails or
    times out is a result, not an error. load_config and runner default to repoconfig.load and checks.run, looked
    up at call time."""
    load_config = load_config or repoconfig.load
    runner = runner or checks.run
    worktree = refuse_unless_ready(flow)
    try:
        with nonblocking_flock(flow.path / ".run.lock"):
            _refuse_unless_stopped(flow)
            cfg = load_config(Path(str(flow.get("repo_root"))))
            command = str(cfg.check_fast)
            out = record.check_output_path(flow, "recheck", "")

            def on_wait(position: int, limit: int) -> None:
                flow.event("check-wait", mode=MODE, position=position, limit=limit)

            flow.set_data(RUNNING_KEY, {"at": (now or (lambda: datetime.now(timezone.utc)))().isoformat(
                timespec="seconds")})
            try:
                result = runner(command, Path(worktree), MODE, int(cfg.check_timeout_secs), out, on_wait=on_wait,
                                agents_dir=flow.path / "agents", flow=flow)
                stamp = (now or (lambda: datetime.now(timezone.utc)))().isoformat(timespec="seconds")
                output = _read(result.output_path)
                rec: Dict[str, Any] = {
                    "at": stamp, "stop_at": _stop_at(flow), "ok": bool(result.ok), "command": command,
                    "tree": result.tree, "fingerprint": fingerprint(worktree),
                    "exit_code": result.exit_code, "timed_out": bool(result.timed_out),
                    "output": result.output_path, "duration_secs": round(float(result.duration_secs), 1),
                    "first_errors": [] if result.ok else first_errors(output),
                }
                flow.set_data(DATA_KEY, rec)
                flow.event("recheck", ok=rec["ok"], tree=rec["tree"], exit_code=rec["exit_code"],
                           timed_out=rec["timed_out"], output=rec["output"], command=command,
                           **checks.timing_fields(result))
                return rec
            finally:
                flow.set_data(RUNNING_KEY, {})
    except LockHeld:
        raise RecheckBusy("another process is already running %s" % flow.name) from None


def summary(rec: Mapping[str, Any]) -> str:
    """The one-line verdict a card or a terminal shows."""
    if rec.get("ok"):
        return CHANGED if rec.get("changed") else PASSES
    if rec.get("timed_out"):
        return FAILS + " (the check timed out)"
    return FAILS


def describe(rec: Mapping[str, Any]) -> str:
    """What `flow3 recheck` prints: the verdict, the command, and the first errors when it failed."""
    lines = ["Recheck: %s." % summary(rec), "  ran: %s (tree %s)" % (rec.get("command"), str(rec.get("tree") or "?")[:12]),
             "  output: %s" % rec.get("output")]
    errors = rec.get("first_errors") or []
    if errors:
        lines.append("  first errors:")
        lines.extend("    " + str(e) for e in errors)
    lines.append("The flow was not resumed; its stop is unchanged.")
    return "\n".join(lines)


def refuse_unless_ready(flow: FlowDir) -> str:
    """The flow's worktree; RecheckRefused unless the flow is stopped and its worktree exists."""
    _refuse_unless_stopped(flow)
    worktree = str(flow.get("worktree") or "")
    if not worktree or not Path(worktree).is_dir():
        raise RecheckRefused("%s has no worktree to check%s"
                             % (flow.name, " (%s is gone)" % worktree if worktree else ""))
    return worktree


def _refuse_unless_stopped(flow: FlowDir) -> None:
    status = flow.flow_state().status
    if status != "stopped":
        raise RecheckRefused("%s is %s; only a stopped flow can be rechecked" % (flow.name, status))


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
