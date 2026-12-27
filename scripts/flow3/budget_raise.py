"""
`flow3 raise-budget ISSUE --usd N`: a higher hard spending limit for one stopped ticket (#1398).

The amount and the time are recorded in the flow's own working data under "budget_raise", and `heal.py` uses the
higher of that and the repo's `budget.hard_usd` for this flow only. flow.yaml is never edited, no other flow is
touched, and the flow is not resumed: a person resumes it when they want the spend to go on.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from scripts.flow3 import record, repoconfig, stop_actions
from scripts.flow3.state import FlowDir
from scripts.workflow.fsutil import LockHeld, nonblocking_flock

DATA_KEY = "budget_raise"


class RaiseRefused(Exception):
    """The limit cannot be raised now, or not to this amount: printed as one line, exit 1."""


class RaiseBusy(Exception):
    """Another process holds the flow's run lock."""


def raised_usd(flow: Any) -> Optional[float]:
    """The flow's recorded limit; None when there is none or the record is not a usable amount."""
    rec = flow.data(DATA_KEY)
    usd = rec.get("usd") if isinstance(rec, dict) else None
    return float(usd) if usd is not None and stop_actions.valid_usd(usd) else None


def effective(flow: Any, hard_usd: float, source: str) -> Tuple[float, str]:
    """The hard limit in force for this flow and where it was set: the recorded raise when it is the higher one."""
    raised = raised_usd(flow)
    if raised is None or raised <= hard_usd:
        return hard_usd, source
    return raised, "this ticket's own raise (flow3 raise-budget)"


def _refuse_unless_budget_stop(flow: FlowDir) -> None:
    status = flow.flow_state().status
    if status != "stopped":
        raise RaiseRefused("%s is %s; only a ticket stopped on its budget can have its limit raised"
                           % (flow.name, status))
    cls = str((record.read_stop(flow) or {}).get("cls") or "")
    if cls != "budget":
        raise RaiseRefused("%s did not stop on its budget (its stop is %s), so its limit is not raised"
                           % (flow.name, cls or "not recorded"))


def run(flow: FlowDir, usd: float, load_config: Optional[Callable[[Path], Any]] = None) -> Dict[str, Any]:
    """Record a new hard limit for a flow stopped on its budget. Returns {usd, from_usd, at, spent_usd}.

    Raises RaiseRefused when the flow is not stopped on its budget, or when `usd` is not a finite amount above the
    limit in force and at most stop_actions.MAX_USD. Raises RaiseBusy when the run lock is held. The stop is read
    again under the lock, so a resume cannot slip in between."""
    load_config = load_config or repoconfig.load
    _refuse_unless_budget_stop(flow)
    if not stop_actions.valid_usd(usd):
        raise RaiseRefused("the new limit must be an amount above 0 and at most %d USD" % int(stop_actions.MAX_USD))
    try:
        with nonblocking_flock(flow.path / ".run.lock"):
            _refuse_unless_budget_stop(flow)
            cfg = load_config(Path(str(flow.get("repo_root"))))
            limit, _ = effective(flow, float(cfg.hard_usd), "")
            if usd <= limit:
                raise RaiseRefused("%.2f USD is not above the limit in force, %.2f USD" % (usd, limit))
            rec: Dict[str, Any] = {"usd": float(usd), "from_usd": limit,
                                   "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                   "spent_usd": round(float(flow.total_cost()), 4)}
            flow.set_data(DATA_KEY, rec)
            flow.event(DATA_KEY, **{k: v for k, v in rec.items() if k != "at"})
            return rec
    except LockHeld:
        raise RaiseBusy("another process is already running %s" % flow.name) from None


def describe(rec: Dict[str, Any]) -> str:
    """What `flow3 raise-budget` prints."""
    lines = ["This ticket's hard limit is now %.2f USD (it was %.2f USD); it has spent %.2f USD."
             % (rec["usd"], rec["from_usd"], rec["spent_usd"])]
    if rec["usd"] <= rec["spent_usd"]:
        lines.append("That is not above what it has already spent, so a resume will stop again.")
    lines.append("Only this ticket changed: flow.yaml is as it was, and the flow was not resumed.")
    return "\n".join(lines)
