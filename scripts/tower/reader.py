"""
Tower reader: flow3 state for one repo, strictly read-only.

`scripts.flow3.inbox.collect` is not used directly because it is not read-only: `is_running` opens
`.run.lock` with O_CREAT, `FlowDir.all` goes through `repo_dir`/`flow_home`, which make directories, and
one bad flow makes it raise. This module walks the flow directories itself with read access only, reuses
flow3's pure helpers (`questions.open_batch`, `questions.render_md`, `record.read_stop`, `inbox._parse`,
`inbox._last_ts`) and produces the same row shapes as `inbox.flow_row` and `inbox.collect`.
"""

import fcntl
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from scripts.flow3 import inbox, questions, record
from scripts.flow3.state import FlowDir


def _home() -> Path:
    """FLOW3_HOME, else ~/.claude/flow3. Never created here."""
    raw = os.environ.get("FLOW3_HOME")
    return Path(raw) if raw else Path.home() / ".claude" / "flow3"


def _skipped(name: str) -> bool:
    return name.startswith("_") or name.startswith("tmp") or name == "slots"


def repos() -> List[str]:
    """Sorted repo names: the directories directly under the flow3 home, minus scratch directories."""
    try:
        children = list(_home().iterdir())
    except OSError:
        return []
    return sorted(p.name for p in children if p.is_dir() and not _skipped(p.name))


def _flow_dirs(repo: str) -> List[FlowDir]:
    if not repo or "/" in repo or repo in (".", ".."):
        return []
    base = _home() / repo
    try:
        children = sorted(base.iterdir())
    except OSError:
        return []
    return [FlowDir(c) for c in children if c.is_dir() and (c / "state.json").exists()]


def _alive(flow: FlowDir, status: str = "running") -> bool:
    """True when a live process holds the run lock. Opens the lock read-only and never creates it.

    Only a ``running`` flow is probed (F25): the probe takes a brief shared flock, and flow3 maps any
    contention on its exclusive non-blocking lock to FlowBusy with no retry. A parked flow
    (``waiting_human``, ``merge_gate``, ``stopped``, ...) is exactly when reply, answer and merge take that
    lock, so it is never probed and reads as not alive; nothing downstream reads ``alive`` for those states.
    """
    if status != "running":
        return False
    try:
        fd = os.open(str(flow.path / ".run.lock"), os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


def _row(flow: FlowDir, events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Same shape as inbox.flow_row, with a read-only liveness probe."""
    doc = flow.load()
    st = flow.flow_state()
    created = inbox._parse(doc.get("created"))
    last = inbox._parse(events[-1].get("ts")) if events else None
    elapsed = (last - created).total_seconds() if created and last else 0.0
    soft = None
    for ev in events:
        if ev.get("kind") == "budget_soft":
            soft = ev
    cost = 0.0
    for ev in events:
        if ev.get("kind") == "call":
            try:
                cost += float(ev.get("cost_usd") or 0.0)
            except (TypeError, ValueError):
                continue
    return {
        "name": flow.name, "repo": str(doc.get("repo") or ""), "issue": int(doc.get("issue") or 0),
        "title": str(doc.get("title") or ""), "stage": st.stage, "status": st.status,
        "review_round": st.review_round, "sendbacks": st.sendbacks,
        "cost_usd": round(cost, 4), "elapsed_secs": round(elapsed, 1),
        "created": str(doc.get("created") or ""), "last_activity": str(events[-1].get("ts")) if events else "",
        "alive": _alive(flow, st.status),
        "over_soft_budget": bool(doc.get("budget_soft_noted")) or soft is not None,
        "soft_usd": soft.get("soft_usd") if soft else None,
    }


def _unreadable(flow: FlowDir, repo: str, exc: BaseException) -> Dict[str, Any]:
    msg = " ".join(("%s: %s" % (type(exc).__name__, exc)).split()) or type(exc).__name__
    return {"name": flow.name, "repo": repo, "status": "unreadable", "error": msg[:300]}


def snapshot(repo: str) -> Dict[str, Any]:
    """Flows, open questions (full cards), merge gates and stops for one repo, as plain data."""
    out: Dict[str, Any] = {"repo": repo, "flows": [], "questions": [], "merge_gates": [], "stops": []}
    for flow in _flow_dirs(repo):
        try:
            events = flow.events()
            row = _row(flow, events)
            if row["repo"] and row["repo"] != repo:
                continue
            item = _items(flow, row, events)
        except Exception as exc:  # a bad flow must not hide the others
            out["flows"].append(_unreadable(flow, repo, exc))
            continue
        out["flows"].append(row)
        for key, value in item.items():
            out[key].append(value)
    for key in ("questions", "merge_gates", "stops"):
        out[key].sort(key=lambda r: str(r.get("since") or ""))
    return out


def _items(flow: FlowDir, row: Dict[str, Any], events: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The question, merge gate or stop this flow contributes (at most one), shaped like inbox.collect."""
    base = {"flow": row["name"], "repo": row["repo"], "issue": row["issue"], "title": row["title"],
            "stage": row["stage"]}
    item: Dict[str, Any] = dict(base)
    if row["status"] == "waiting_human":
        batch = questions.open_batch(flow)
        if batch is None:
            item.update(since=inbox._last_ts(events, "park") or row["last_activity"], cards=[], markdown="",
                        note="parked, but no open question batch is recorded")
        else:
            cards = [c for c in batch.get("cards") or [] if isinstance(c, dict) and c.get("status") == "open"]
            note = "" if cards else "every question is answered; the flow continues when the answer is sent"
            item.update(since=str(batch.get("created") or "") or row["last_activity"], cards=cards,
                        markdown=questions.render_md(batch), note=note)
        return {"questions": item}
    if row["status"] == "merge_gate":
        item.update(since=inbox._last_ts(events, "merge_gate") or row["last_activity"],
                    see="%s gate %d" % (inbox.DRIVER, row["issue"]))
        return {"merge_gates": item}
    if row["status"] == "stopped":
        stop = record.read_stop(flow) or {}
        item.update(since=inbox._last_ts(events, "stop") or row["last_activity"], cls=str(stop.get("cls") or ""),
                    reason=str(stop.get("reason") or ""), evidence=stop.get("evidence"),
                    resume_command=str(stop.get("resume_command") or ""))
        return {"stops": item}
    return {}


def worktree_path(flow: Dict[str, Any]) -> Optional[str]:
    """The worktree recorded in the flow's state.json, or None (empty, absent or unreadable)."""
    repo, name = str(flow.get("repo") or ""), str(flow.get("name") or "")
    if not repo or not name or "/" in repo or "/" in name or name in (".", ".."):
        return None
    try:
        doc = FlowDir(_home() / repo / name).load()
    except Exception:
        return None
    wt = doc.get("worktree")
    return wt if isinstance(wt, str) and wt else None


__all__ = ["repos", "snapshot", "worktree_path"]
