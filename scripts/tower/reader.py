"""
Tower reader: flow3 state for one repo, strictly read-only.

Tower owns the directory walk, the read-only liveness probe (`_alive`), the tolerant event reader
(`_events`) and per-flow error isolation. It takes its row and item shapes from `inbox.build_row` and
`inbox.item_for`, the two halves of `inbox.flow_entry`, and its timestamps from `inbox.parse_ts` and
`inbox.last_ts`, so it matches `inbox.collect` without calling it and without copying the inbox row logic.
`snapshot` calls `build_row` and `item_for` separately so it can skip another repo's flow before building
that flow's item; `flow_detail` uses only `build_row`. `collect` is not read-only (`is_running` opens
`.run.lock` with O_CREAT, and `FlowDir.all` makes directories).
"""

import fcntl
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from scripts.flow3 import hold as flow_hold
from scripts.flow3 import budget_raise, inbox, record, signoff, stop_actions, stop_card, stop_copy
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


def _load_holds(repo: str) -> Tuple[List[Any], Callable[[Any], List[Dict[str, Any]]]]:
    """The repo's active holds, and a function giving the hold dicts covering one issue.

    Membership of each epic hold is read once here. Fails closed: a holds directory that cannot be listed counts
    as a repo hold, and an epic hold whose members cannot be read covers every issue.
    """
    try:
        holds = flow_hold.active(repo)
    except Exception as exc:
        holds = [flow_hold.Hold(id="", repo=repo, scope="repo", target=None, reason="hold check failed: %s" % exc,
                                placed_at="", placed_by="unknown")]
    members: Dict[int, Optional[List[int]]] = {}

    def covering(issue: Any) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for h in holds:
            if h.scope == "repo":
                covers = True
            elif h.scope == "ticket":
                covers = h.target == issue
            elif h.target is None:
                covers = False
            else:
                if h.target not in members:
                    try:
                        members[h.target] = flow_hold.epic_members(repo, h.target)
                    except Exception:
                        members[h.target] = None  # unknown, not empty
                known = members.get(h.target)
                covers = known is None or issue in known
            if covers:
                out.append(h.to_dict())
        if isinstance(issue, int):
            # A draining (or unreadable) shutdown record, or the wait to be restarted; never both.
            cover = flow_hold.shutdown_cover(repo, issue)
            if cover is not None:
                out.append(cover[1])
        return out

    return holds, covering


def hold_cover(repo: str) -> Callable[[Any], List[Dict[str, Any]]]:
    """A function giving the hold dicts covering one issue: the same one the flow rows' `held_by` uses."""
    return _load_holds(repo)[1]


def snapshot(repo: str) -> Dict[str, Any]:
    """Flows, open questions (full cards), merge gates, stops and holds for one repo, as plain data."""
    out: Dict[str, Any] = {"repo": repo, "flows": [], "questions": [], "merge_gates": [], "stops": [],
                           "human_steps": []}
    holds, covering = _load_holds(repo)
    out["holds"] = [h.to_dict() for h in holds]
    for flow in _flow_dirs(repo):
        try:
            events = _events(flow.path)
            # The one place a bad flow becomes an unreadable row.
            row = inbox.build_row(flow, events, _alive)
            if row["repo"] and row["repo"] != repo:
                continue
            item = inbox.item_for(flow, row, events)
            view = inbox.steps_view(flow) or {}
        except Exception as exc:  # a bad flow must not hide the others
            out["flows"].append(inbox.unreadable_row(flow.name, repo, exc))
            continue
        # Step counts and steps_only on the flow row: the Board's "your turn (n/m)" card and the waits read them.
        row["steps_total"] = int(view.get("total") or 0)
        row["steps_done"] = int(view.get("done") or 0)
        row["steps_open"] = int(view.get("open") or 0)
        row["steps_only"] = bool(view.get("steps_only") or row.get("steps_only"))
        if item is not None and item[0] == "stops":
            row["stop_cls"] = item[1].get("cls")  # the Board tells a parked (held) stop from one to act on
            if item[1].get("cls") == "dependency":  # the issue it waits on: the orchestrator looks up its state
                row["waiting_on"] = stop_copy.waiting_on(item[1].get("reason"))
            if item[1].get("cls") == "not_fit":  # the Board's card shows the same "not for flow3" tag
                row["suitability"] = item[1].get("suitability") or None
        out["flows"].append(row)
        if item is not None:
            out[item[0]].append(item[1])
    for row in out["flows"]:
        try:
            issue = row.get("issue")
            done = row.get("status") == "done"  # nothing is left to hold
            row["held_by"] = covering(issue) if isinstance(issue, int) and not done else []
        except Exception:  # a hold that cannot be resolved must not hide the flow
            row["held_by"] = []
        issue = row.get("issue")
        if isinstance(issue, int) and row.get("status") != "done":
            skipped = inbox.not_restarted(repo, issue)
            if skipped is not None:
                row["shutdown_skip"] = skipped
    for key in ("questions", "merge_gates", "stops", "human_steps"):
        out[key].sort(key=lambda r: str(r.get("since") or ""))
    return out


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


def merge_recap(repo: str, flow: str) -> Dict[str, Any]:
    """What the merge card shows about one flow: branch against base, warnings, and the flow's own record."""
    from scripts.tower import mergecard

    return mergecard.build(FlowDir(_flow_path(repo, flow)), repo)


def _events(path: Path) -> List[Dict[str, Any]]:
    """events.jsonl rows; a missing file, a partial last line or a junk line is skipped.

    Tower is a viewer and skips bad lines on purpose; flow3's FlowDir.events stays strict.
    """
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
    start, end = inbox.parse_ts(a), inbox.parse_ts(b)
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


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _split_plan(fd: FlowDir) -> Optional[Dict[str, Any]]:
    """The plan stage's ``split`` dict, or None when absent or unreadable. Never reads stop.json."""
    try:
        split = fd.data("plan").get("split")
    except Exception:
        return None
    return split if isinstance(split, dict) else None


def _split_children(split: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Filed children as {number, title, depends_on}; depends_on is None (unknown) when the record has no list,
    or when the list holds anything that is not an int."""
    if split is None:
        return []
    filed = split.get("filed")
    if not isinstance(filed, list):
        return []
    out: List[Dict[str, Any]] = []
    for rec in filed:
        if not isinstance(rec, dict) or not _is_int(rec.get("number")):
            continue
        deps = rec.get("depends_on")
        depends_on = deps if isinstance(deps, list) and all(_is_int(d) for d in deps) else None
        if depends_on is not None:
            depends_on = list(depends_on)
        out.append({"number": rec["number"], "title": str(rec.get("title") or ""), "depends_on": depends_on})
    return out


def _split_complete(split: Optional[Dict[str, Any]]) -> Optional[bool]:
    """True/False once a split was chosen (done flag), None when no split was chosen."""
    if split is None or split.get("choice") != "split":
        return None
    return bool(split.get("done"))


def _suite_scan(fd: FlowDir) -> Optional[Dict[str, Any]]:
    """The merge step's suite scan (state, missing, line, tooltip, hint), or None when absent or malformed."""
    try:
        scan = fd.data("merge").get("suite_scan")
    except Exception:
        return None
    if not isinstance(scan, dict):
        return None
    state, missing = scan.get("state"), scan.get("missing")
    line, tooltip, hint = scan.get("line"), scan.get("tooltip"), scan.get("hint")
    if state not in ("seen", "missing", "skipped", "assumed", "unchecked") or not isinstance(missing, list) or not all(isinstance(m, str) for m in missing):
        return None
    if not all(isinstance(v, str) for v in (line, tooltip, hint)):
        return None
    return {"state": state, "missing": list(missing), "line": line, "tooltip": tooltip, "hint": hint}


def flow_detail(repo: str, flow: str) -> Dict[str, Any]:
    """Everything the flow-detail view shows for one flow, read-only. Raises FlowDetailError.

    400 for a bad name, 404 for no such flow, 422 when state.json cannot be read. A missing events,
    journal or questions file reads as empty and a partial last events line is ignored.
    """
    path = _flow_path(repo, flow)
    fd = FlowDir(path)
    try:
        doc = fd.load()
        events = _events(path)
        row = inbox.build_row(fd, events, _alive)
    except Exception as exc:
        msg = " ".join(("%s: %s" % (type(exc).__name__, exc)).split())
        raise FlowDetailError(422, "flow state unreadable: %s" % msg[:200]) from None
    pr = doc.get("pr")
    out: Dict[str, Any] = {
        "name": flow, "repo": row["repo"] or repo, "issue": row["issue"],
        "title": row["title"], "stage": row["stage"], "status": row["status"],
        "review_round": row["review_round"], "sendbacks": row["sendbacks"], "cost_usd": row["cost_usd"],
        "created": row["created"], "last_activity": row["last_activity"],
        "total_secs": row["elapsed_secs"],
        "alive": row["alive"],
        "worktree": doc.get("worktree") if isinstance(doc.get("worktree"), str) else None,
        "branch": doc.get("branch") if isinstance(doc.get("branch"), str) else None,
        "base": doc.get("base") if isinstance(doc.get("base"), str) else None,
        "pr": pr if isinstance(pr, (str, dict, int)) else None,
        "stages": _stages(events), "journal": _journal(path), "calls": _calls(events),
    }
    skipped = inbox.not_restarted(repo, row["issue"]) if row["status"] != "done" else None
    if skipped is not None:
        out["shutdown_skip"] = skipped
    out.update(_checks(path, events))
    out.update(_heals_stops(events))
    out.update(_questions(path, flow, repo))
    split = _split_plan(fd)
    out["split_children"] = _split_children(split)
    out["split_complete"] = _split_complete(split)
    scan = _suite_scan(fd)
    if scan is not None:
        out["suite_scan"] = scan
    stop =record.read_stop(fd) if row["status"] == "stopped" else None
    if isinstance(stop, dict):
        raw, stop = stop, dict(stop)
        stop["blocked"] = inbox.blocked_view(stop.get("blocked"), stop.get("released"))
        stop["dirty"] = record.uncommitted(str(stop.get("worktree") or doc.get("worktree") or ""))
        stop["dirty_protected"] = record.protected_dirty(fd, stop["dirty"])
        stop["git_in_progress"] = record.git_in_progress(fd)
        stop["last_refusal"] = inbox.last_refusal(stop.get("tried"))
        stop["followups"], stop["waited_on_by"] = signoff.public_rows(fd), inbox.waited_on_by(row)
        unsigned_split = stop.get("cls") == "split" and bool(stop["followups"])
        stop["copy"] = (stop_copy.split_unsigned(len(stop["followups"])) if unsigned_split
                        else stop_copy.describe_stop(raw))  # plain wording (#1396), the same as the inbox's
        # The stop's own headline, actions and card only leave here checked (#1420).
        headline = stop_actions.headline_for(raw)
        if headline and not unsigned_split:
            stop["copy"]["headline"] = headline
        # The raw headline and failing test names are not sent on: only the checked copy carries them (#1420, #1510).
        stop.pop("headline", None)
        stop.pop("failing_tests", None)
        stop["actions"] = stop_actions.actions_for(raw.get("cls"), raw.get("reason"), raw,
                                                   raised_usd=budget_raise.raised_usd(fd))
        if unsigned_split:  # its sub-tickets carry the work, so there is nothing to resume (#1290)
            stop["actions"] = [dict(x, recommended=False) for x in stop["actions"] if x["kind"] != "resume"]
        stop["card"] = stop_card.view(raw)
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
