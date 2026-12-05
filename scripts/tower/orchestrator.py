"""Tower per-repo orchestrator: consume commands, admit and launch tickets, record the timeline.

One orchestrator per repo, enforced by an flock on ``$TOWER_HOME/<repo>/orchestrator.lock`` (taken by
``acquire``/``run_forever``, never by ``tick``). Every flow3 call goes through the injected gateway
(``scripts.tower.flow3cli.Gateway``); the orchestrator never merges on its own, only a ``merge`` command
does. flow3 state is only ever read.

Public API:
  Orchestrator(repo, repo_root, gateway, cfg)
    acquire() / release()
    tick(now) -> {"consumed", "errors", "launched", "done"}
    run_forever(poll_secs=5, max_ticks=None)
"""
from __future__ import annotations

import contextlib
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Union

from . import commands, precedents, reader, tickets, timeline
from .paths import repo_dir
from .store import LockBusy, atomic_write_json, locked, read_json

DEFAULT_MAX_RUNNING = 2


def _one_line(exc: BaseException) -> str:
    text = " ".join(("%s: %s" % (type(exc).__name__, exc)).split())
    return text or type(exc).__name__


def _gateway_error(res: Any) -> Optional[str]:
    """A one-line error for a gateway result with a non-zero, non-None exit, else None."""
    if not isinstance(res, dict):
        return None
    code = res.get("exit")
    if code is None or code == 0:
        return None
    detail = " ".join(str(res.get("stderr") or "").split())
    msg = "flow3 exited %s" % (code,)
    return "%s: %s" % (msg, detail[:300]) if detail else msg


class Orchestrator:
    def __init__(self, repo: str, repo_root: Union[str, Path], gateway: Any,
                 cfg: Optional[dict[str, Any]] = None) -> None:
        self.dir = repo_dir(repo)  # validates the name; no I/O
        self.repo = repo
        self.repo_root = str(repo_root)
        self.gateway = gateway
        self.cfg: dict[str, Any] = dict(cfg or {})
        self._lock: Optional[contextlib.ExitStack] = None
        self._flows: list[dict[str, Any]] = []

    # ---- the one-per-repo lock ----------------------------------------------------------------------
    def acquire(self) -> None:
        """Hold an exclusive non-blocking flock on <repo>/orchestrator.lock until release()."""
        if self._lock is not None:
            return
        stack = contextlib.ExitStack()
        try:
            stack.enter_context(locked(self.dir / "orchestrator.lock", blocking=False))
        except LockBusy:
            stack.close()
            raise SystemExit("tower: another orchestrator is already running for repo %s" % self.repo) from None
        self._lock = stack

    def release(self) -> None:
        if self._lock is not None:
            self._lock.close()
            self._lock = None

    # ---- control.json -------------------------------------------------------------------------------
    def _control(self) -> dict[str, Any]:
        try:
            data = read_json(self.dir / "control.json", {})
        except (OSError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    def _write_control(self, paused: bool) -> None:
        current = self._control()
        want = dict(current)
        want.update(paused=bool(paused), repo_root=self.repo_root)
        if want != current or not (self.dir / "control.json").exists():
            atomic_write_json(self.dir / "control.json", want)

    # ---- flows --------------------------------------------------------------------------------------
    def _flow_for(self, issue: int, refresh: bool = False) -> Optional[dict[str, Any]]:
        """The newest readable flow row for ``issue``, from this tick's snapshot (or a fresh one)."""
        flows = reader.snapshot(self.repo)["flows"] if refresh else self._flows
        rows = [f for f in flows if f.get("issue") == issue and f.get("status") != "unreadable"]
        if not rows:
            return None if refresh else self._flow_for(issue, refresh=True)
        return max(rows, key=lambda f: (str(f.get("created") or ""), str(f.get("name") or "")))

    def _questions(self, issue: int) -> list[dict[str, Any]]:
        """The cards of the issue's questions.json (read-only); [] when there is none."""
        flow = self._flow_for(issue)
        if flow is None:
            return []
        name = str(flow.get("name") or "")
        if not name or "/" in name or name in (".", ".."):
            return []
        try:
            batch = read_json(reader._home() / self.repo / name / "questions.json", None)
        except (OSError, ValueError):
            return []
        if not isinstance(batch, dict):
            return []
        return [c for c in batch.get("cards") or [] if isinstance(c, dict)]

    # ---- commands -----------------------------------------------------------------------------------
    def _gw(self, call: Callable[..., Any], *args: Any) -> dict[str, Any]:
        res = call(*args)
        err = _gateway_error(res)
        return {"ok": err is None, "error": err, "gateway": _jsonable(res)}

    def _reply(self, cid: str, issue: int, text: str) -> dict[str, Any]:
        before = [c for c in self._questions(issue) if c.get("status") == "open"]
        out = self._gw(self.gateway.reply, self.repo, issue, text)
        after = {str(c.get("id")): c for c in self._questions(issue)}
        cards = []
        for c in before:
            now = after.get(str(c.get("id")), {})
            answered = now.get("status") == "answered"
            question = c.get("decision") or c.get("question") or ""
            cards.append({"card": c.get("id"), "question": question, "before": "open",
                          "after": "answered" if answered else "open",
                          "answer": now.get("answer") if answered else None})
        atomic_write_json(self.dir / "receipts" / ("%s.json" % cid),
                          {"command": cid, "issue": issue, "cards": cards})
        out["receipt"] = cid
        return out

    def _handle(self, cmd: dict[str, Any]) -> dict[str, Any]:
        kind, p, cid = cmd.get("kind"), cmd.get("payload") or {}, str(cmd.get("id"))
        commands.validate(kind, p)
        repo = self.repo
        if kind == "add":
            tickets.add(repo, p["issue"], p["title"], p.get("priority") or "normal",
                        p.get("depends_on") or [], p.get("epic"))
        elif kind == "set_priority":
            tickets.set_priority(repo, p["issue"], p["priority"])
        elif kind == "pause":
            self._write_control(bool(p["paused"]))
        elif kind == "retire_precedent":
            precedents.set_retired(repo, p["decision_key"], bool(p["retired"]))
        elif kind == "resume":
            return self._gw(self.gateway.resume, repo, p["issue"])
        elif kind == "reply":
            return self._reply(cid, p["issue"], p["text"])
        elif kind == "answer_option":
            return self._gw(self.gateway.answer_option, repo, p["issue"], p["card"], p["option"])
        elif kind == "merge":
            return self._gw(self.gateway.merge, repo, p["issue"], p["action"], p.get("notes") or "")
        else:  # validate() refuses unknown kinds; kept for safety
            raise ValueError("unknown command kind: %r" % (kind,))
        return {"ok": True, "error": None}

    def _consume(self) -> tuple[list[str], list[str]]:
        consumed: list[str] = []
        errors: list[str] = []
        for cmd in commands.pending(self.repo):
            cid = str(cmd.get("id"))
            try:
                result = self._handle(cmd)
            except Exception as exc:
                result = {"ok": False, "error": _one_line(exc)}
            try:
                commands.complete(self.repo, cid, result)
            except Exception:
                continue  # never completable (vanished or bad id): not consumed by us
            consumed.append(cid)
            if not result.get("ok"):
                errors.append(cid)
        return consumed, errors

    # ---- the loop -----------------------------------------------------------------------------------
    def _max_running(self) -> int:
        try:
            return int(self.cfg.get("max_running", DEFAULT_MAX_RUNNING))
        except (TypeError, ValueError):
            return DEFAULT_MAX_RUNNING

    def tick(self, now: datetime) -> dict[str, Any]:
        """One pass: timeline, commands, done tickets, launches. See the module docstring."""
        snap = reader.snapshot(self.repo)
        flows = [f for f in snap.get("flows") or [] if isinstance(f, dict)]
        self._flows = flows
        timeline.observe(self.repo, [f for f in flows if f.get("status") != "unreadable"], now)

        self._write_control(bool(self._control().get("paused", False)))
        consumed, errors = self._consume()

        # Commands may have changed nothing on disk in flow3, but re-read so done/launch see fresh state.
        flows = [f for f in reader.snapshot(self.repo).get("flows") or []
                 if isinstance(f, dict) and f.get("status") != "unreadable"]
        self._flows = flows
        by_issue: dict[int, list[dict[str, Any]]] = {}
        for f in flows:
            if isinstance(f.get("issue"), int):
                by_issue.setdefault(f["issue"], []).append(f)

        done: list[int] = []
        for tk in tickets.load(self.repo):
            if tk.get("state") in ("done", "removed"):
                continue
            if any(f.get("status") == "done" for f in by_issue.get(tk["issue"], [])):
                tickets.set_state(self.repo, tk["issue"], "done")
                done.append(tk["issue"])

        launched: list[int] = []
        launch_errors: list[dict[str, Any]] = []
        if not self._control().get("paused", False):
            rows = tickets.load(self.repo)
            unseen = sum(1 for tk in rows if tk.get("state") == "launched" and tk["issue"] not in by_issue)
            pick = tickets.next_to_launch(rows, flows, max(0, self._max_running() - unseen))
            for tk in pick["launch"]:
                try:
                    res = self.gateway.run_detached(self.repo_root, tk["issue"], tk.get("title") or "",
                                                    tk.get("priority") or "normal", repo=self.repo)
                    err = _gateway_error(res)
                except Exception as exc:
                    err = _one_line(exc)
                if err is not None:  # stays queued; tried again next tick
                    launch_errors.append({"issue": tk["issue"], "error": err})
                    continue
                tickets.set_state(self.repo, tk["issue"], "launched")
                launched.append(tk["issue"])

        return {"consumed": consumed, "errors": errors, "launched": launched, "done": done,
                "launch_errors": launch_errors}

    def run_forever(self, poll_secs: float = 5, max_ticks: Optional[int] = None) -> None:
        """acquire(), then tick repeatedly (sleeping poll_secs between); release on return."""
        self.acquire()
        try:
            n = 0
            while max_ticks is None or n < max_ticks:
                self.tick(datetime.now(timezone.utc))
                n += 1
                if max_ticks is not None and n >= max_ticks:
                    break
                time.sleep(poll_secs)
        finally:
            self.release()


def _jsonable(res: Any) -> Any:
    """A gateway result trimmed to JSON-safe fields for the command result."""
    if not isinstance(res, dict):
        return None
    keep = ("argv", "exit", "stdout", "stderr", "dry_run")
    return {k: res[k] for k in keep if k in res}


__all__ = ["Orchestrator", "DEFAULT_MAX_RUNNING"]
