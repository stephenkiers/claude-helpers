"""
Tower reader: flow3 state for one repo, strictly read-only.

`scripts.flow3.inbox.collect` is not used directly because it is not read-only: `is_running` opens
`.run.lock` with O_CREAT, `FlowDir.all` goes through `repo_dir`/`flow_home`, which make directories, and
one bad flow makes it raise. This module walks the flow directories itself with read access only, reuses
flow3's pure helpers (`questions.open_batch`, `questions.render_md`, `record.read_stop`, `inbox._parse`,
`inbox._last_ts`) and produces the same row shapes as `inbox.flow_row` and `inbox.collect`.
"""

import fcntl
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from scripts.flow3 import inbox, questions, record
from scripts.flow3.state import FlowDir


def _home() -> Path:
    """FLOW3_HOME, else ~/.claude/flow3. Never created here."""
    from scripts.flow3 import tickets

    return tickets.home_dir()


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


def _blocked_view(raw: Any) -> Optional[Dict[str, Any]]:
    """The stop's blocked record with only the known string and list fields kept, or None when absent."""
    if not isinstance(raw, dict):
        return None
    out: Dict[str, Any] = {}
    for key in ("needs", "what", "said", "log", "log_tail"):
        if isinstance(raw.get(key), str):
            out[key] = raw[key]
    files = raw.get("files")
    out["files"] = [f for f in files if isinstance(f, str)] if isinstance(files, list) else []
    return out


def _last_refusal(tried: Any) -> Optional[str]:
    """The latest 'resume refused' note on a stop's tried list, or None: why the last resume was refused."""
    if not isinstance(tried, list):
        return None
    refusals = [t for t in tried if isinstance(t, str) and t.startswith(record.REFUSAL_PREFIX)]
    return refusals[-1] if refusals else None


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
        head = flow.data("ship").get("head")
        item.update(since=inbox._last_ts(events, "merge_gate") or row["last_activity"],
                    created=row["created"],
                    see="%s gate %d" % (inbox.DRIVER, row["issue"]),
                    head=head if isinstance(head, str) and _HEAD_RE.fullmatch(head) else None)
        return {"merge_gates": item}
    if row["status"] == "stopped":
        stop = record.read_stop(flow) or {}
        wt = stop.get("worktree") if isinstance(stop.get("worktree"), str) and stop.get("worktree") else None
        item.update(since=inbox._last_ts(events, "stop") or row["last_activity"], cls=str(stop.get("cls") or ""),
                    reason=str(stop.get("reason") or ""), evidence=stop.get("evidence"),
                    resume_command=str(stop.get("resume_command") or ""),
                    blocked=_blocked_view(stop.get("blocked")), worktree=wt or worktree_path(row),
                    dirty=record.uncommitted(wt or worktree_path(row) or ""),
                    git_in_progress=record.git_in_progress(flow), last_refusal=_last_refusal(stop.get("tried")))
        item["dirty_protected"] = record.protected_dirty(flow, item["dirty"])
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


# ---- flow detail -------------------------------------------------------------------------------
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,200}$")
_LOG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,200}\.log$")
_JOURNAL_HEAD = re.compile(r"^## (\S+)\s*$")
_HEAD_RE = re.compile(r"[0-9a-f]{7,64}")  # used with fullmatch: a trailing newline does not pass
MAX_JOURNAL = 500
MAX_LOG_BYTES = 256 * 1024
_MAX_EST_CHECK_SECS = 6 * 3600.0


class FlowDetailError(Exception):
    """A flow-detail request that cannot be served, with the HTTP status the server should use."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _flow_path(repo: str, flow: str) -> Path:
    """The flow's folder, validated. Never creates anything. Raises FlowDetailError (400 or 404)."""
    if not _NAME_RE.match(repo or "") or not _NAME_RE.match(flow or "") or ".." in repo or ".." in flow:
        raise FlowDetailError(400, "invalid repo or flow")
    path = _home() / repo / flow
    if not path.is_dir() or path.is_symlink():
        raise FlowDetailError(404, "no such flow")
    return path


def _events(path: Path) -> List[Dict[str, Any]]:
    """events.jsonl rows; a missing file, a partial last line or a junk line is skipped."""
    try:
        text = (path / "events.jsonl").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    rows: List[Dict[str, Any]] = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _num(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def _secs(a: Any, b: Any) -> Optional[float]:
    start, end = inbox._parse(a), inbox._parse(b)
    return round((end - start).total_seconds(), 1) if start and end else None


def _log_file(flow_path: Path, name: str) -> Optional[Path]:
    """The regular, non-symlink file ``checks/<name>`` of this flow, or None."""
    if not _LOG_RE.match(name or "") or ".." in name:
        return None
    try:
        checks = (flow_path / "checks").resolve()
        cand = checks / name
        if cand.is_symlink() or not cand.is_file() or cand.resolve().parent != checks:
            return None
    except OSError:
        return None
    return cand


def _log_name(flow_path: Path, output: Any) -> Optional[str]:
    """The check log's file name when it is a regular file directly inside this flow's checks/, else None."""
    if not isinstance(output, str) or not output:
        return None
    name = os.path.basename(output)
    return name if _log_file(flow_path, name) is not None else None


def _journal(flow_path: Path) -> List[Dict[str, str]]:
    """journal.md sections ("## <ts>" then text), newest first."""
    try:
        text = (flow_path / "journal.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    entries: List[Dict[str, str]] = []
    ts: Optional[str] = None
    body: List[str] = []
    for line in text.splitlines():
        m = _JOURNAL_HEAD.match(line)
        if m:
            if ts is not None:
                entries.append({"ts": ts, "text": "\n".join(body).strip()})
            ts, body = m.group(1), []
        else:
            body.append(line)
    if ts is not None:
        entries.append({"ts": ts, "text": "\n".join(body).strip()})
    entries.reverse()
    return entries[:MAX_JOURNAL]


def _stages(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One entry per stage run, in order. Calls are costed to the stage that was open when they ran."""
    out: List[Dict[str, Any]] = []
    seen: Dict[str, int] = {}
    cur: Optional[Dict[str, Any]] = None
    for ev in events:
        kind = ev.get("kind")
        if kind == "stage_start":
            name = str(ev.get("stage") or "")
            seen[name] = seen.get(name, 0) + 1
            cur = {"stage": name, "run": seen[name], "start": ev.get("ts"), "end": None, "outcome": None,
                   "duration_secs": None, "cost_usd": 0.0, "calls": 0}
            out.append(cur)
        elif kind == "stage_end" and cur is not None and cur["stage"] == str(ev.get("stage") or ""):
            cur["end"], cur["outcome"] = ev.get("ts"), ev.get("outcome")
            cur["duration_secs"] = _secs(cur["start"], ev.get("ts"))
        elif kind == "call" and cur is not None:
            cur["cost_usd"] += _num(ev.get("cost_usd")) or 0.0
            cur["calls"] += 1
    for st in out:
        st["cost_usd"] = round(st["cost_usd"], 4)
    return out


def _calls(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    stage = ""
    for ev in events:
        if ev.get("kind") == "stage_start":
            stage = str(ev.get("stage") or "")
        elif ev.get("kind") == "call":
            ms = _num(ev.get("duration_ms"))
            out.append({"ts": ev.get("ts"), "stage": stage, "role": str(ev.get("role") or ""),
                        "label": str(ev.get("label") or ""), "model": str(ev.get("model") or ""),
                        "duration_secs": round(ms / 1000.0, 1) if ms is not None else None,
                        "turns": ev.get("num_turns"), "cost_usd": round(_num(ev.get("cost_usd")) or 0.0, 4),
                        "ok": ev.get("ok") is not False})
    return out


def _checks(flow_path: Path, events: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Check rows (duration estimated from the previous event when the event carries none) and queue waits."""
    checks: List[Dict[str, Any]] = []
    waits: List[Dict[str, Any]] = []
    prev_ts: Any = None
    waiting: Optional[Dict[str, Any]] = None
    for ev in events:
        kind = ev.get("kind")
        if kind == "check-wait":
            waiting = {"ts": ev.get("ts"), "mode": str(ev.get("mode") or ""), "position": ev.get("position"),
                       "limit": ev.get("limit")}
            waits.append(waiting)
        elif kind == "check":
            dur = _num(ev.get("duration_secs"))
            ms = _num(ev.get("duration_ms"))
            if dur is None and ms is not None:
                dur = ms / 1000.0
            estimated = False
            if dur is None:
                dur = _secs(prev_ts, ev.get("ts"))
                estimated = dur is not None
                if dur is not None and not 0 <= dur <= _MAX_EST_CHECK_SECS:
                    dur, estimated = None, False
            checks.append({"ts": ev.get("ts"), "mode": str(ev.get("mode") or ""), "ok": bool(ev.get("ok")),
                           "exit_code": ev.get("exit_code"), "timed_out": bool(ev.get("timed_out")),
                           "duration_secs": dur, "duration_estimated": estimated,
                           "waited": waiting, "log": _log_name(flow_path, ev.get("output"))})
            waiting = None
        prev_ts = ev.get("ts")
    return {"checks": checks, "waits": waits}


def _heals_stops(events: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    heals = [{"ts": e.get("ts"), "cause": str(e.get("cls") or ""), "action": str(e.get("action") or ""),
              "model": e.get("model"), "commit": e.get("committed")} for e in events if e.get("kind") == "heal"]
    stops = [{"ts": e.get("ts"), "cls": str(e.get("cls") or ""), "reason": str(e.get("reason") or ""),
              "stage": e.get("stage")} for e in events if e.get("kind") == "stop"]
    return {"heals": heals, "stops": stops}


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def _questions(flow_path: Path, flow_name: str, repo: str) -> Dict[str, List[Dict[str, Any]]]:
    """Open cards from questions.json, and past answers from the repo's decisions.jsonl for this flow."""
    open_cards: List[Dict[str, Any]] = []
    doc = _read_json(flow_path / "questions.json")
    if isinstance(doc, dict):
        for card in doc.get("cards") or []:
            if isinstance(card, dict) and card.get("status") == "open":
                open_cards.append({"id": str(card.get("id") or ""), "kind": str(card.get("kind") or ""),
                                   "stage": str(card.get("stage") or doc.get("stage") or ""),
                                   "decision": str(card.get("decision") or card.get("question") or "")})
    answered: List[Dict[str, Any]] = []
    try:
        text = (_home() / repo / "decisions.jsonl").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("flow") == flow_name:
            answer = row.get("answer_text") or row.get("answer")
            raw = row.get("options")
            options: list[Any] = raw if isinstance(raw, list) else []
            answered.append({"id": str(row.get("id") or ""), "ts": row.get("ts"), "stage": row.get("stage"),
                             "question": str(row.get("question") or ""),
                             "answer": answer if isinstance(answer, str) else json.dumps(answer),
                             "source": row.get("source"),
                             "options": [str(o.get("id")) for o in options if isinstance(o, dict)]})
    return {"open_questions": open_cards, "answered_questions": answered[-100:]}


def flow_detail(repo: str, flow: str) -> Dict[str, Any]:
    """Everything the flow-detail view shows for one flow, read-only. Raises FlowDetailError.

    400 for a bad name, 404 for no such flow, 422 when state.json cannot be read. A missing events,
    journal or questions file reads as empty and a partial last events line is ignored.
    """
    path = _flow_path(repo, flow)
    fd = FlowDir(path)
    try:
        doc = fd.load()
        st = fd.flow_state()
    except Exception as exc:
        msg = " ".join(("%s: %s" % (type(exc).__name__, exc)).split())
        raise FlowDetailError(422, "flow state unreadable: %s" % msg[:200]) from None
    events = _events(path)
    created = inbox._parse(doc.get("created"))
    last = inbox._parse(events[-1].get("ts")) if events else None
    cost = sum(_num(e.get("cost_usd")) or 0.0 for e in events if e.get("kind") == "call")
    pr = doc.get("pr")
    out: Dict[str, Any] = {
        "name": flow, "repo": str(doc.get("repo") or repo), "issue": int(doc.get("issue") or 0),
        "title": str(doc.get("title") or ""), "stage": st.stage, "status": st.status,
        "review_round": st.review_round, "sendbacks": st.sendbacks, "cost_usd": round(cost, 4),
        "created": str(doc.get("created") or ""), "last_activity": str(events[-1].get("ts")) if events else "",
        "total_secs": round((last - created).total_seconds(), 1) if created and last else 0.0,
        "alive": _alive(fd, st.status),
        "worktree": doc.get("worktree") if isinstance(doc.get("worktree"), str) else None,
        "branch": doc.get("branch") if isinstance(doc.get("branch"), str) else None,
        "base": doc.get("base") if isinstance(doc.get("base"), str) else None,
        "pr": pr if isinstance(pr, (str, dict, int)) else None,
        "stages": _stages(events), "journal": _journal(path), "calls": _calls(events),
    }
    out.update(_checks(path, events))
    out.update(_heals_stops(events))
    out.update(_questions(path, flow, repo))
    stop = record.read_stop(fd) if st.status == "stopped" else None
    if isinstance(stop, dict):
        stop = dict(stop)
        stop["blocked"] = _blocked_view(stop.get("blocked"))
        stop["dirty"] = record.uncommitted(str(stop.get("worktree") or doc.get("worktree") or ""))
        stop["dirty_protected"] = record.protected_dirty(fd, stop["dirty"])
        stop["git_in_progress"] = record.git_in_progress(fd)
        stop["last_refusal"] = _last_refusal(stop.get("tried"))
    out["stop"] = stop if isinstance(stop, dict) else None
    return out


def flow_check_log(repo: str, flow: str, name: str) -> Dict[str, Any]:
    """The tail of one check log, only from this flow's checks/ directory. Raises FlowDetailError."""
    path = _flow_path(repo, flow)
    file = _log_file(path, name)
    if file is None:
        raise FlowDetailError(404, "no such log")
    try:
        size = file.stat().st_size
        with open(str(file), "rb") as fh:
            if size > MAX_LOG_BYTES:
                fh.seek(size - MAX_LOG_BYTES)
            data = fh.read(MAX_LOG_BYTES)
    except OSError:
        raise FlowDetailError(404, "no such log") from None
    return {"name": name, "text": data.decode("utf-8", errors="replace"), "truncated": size > MAX_LOG_BYTES}


__all__ = ["repos", "snapshot", "worktree_path", "flow_detail", "flow_check_log", "FlowDetailError"]
