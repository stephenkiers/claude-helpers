"""Tower's loopback API server: token, Host/Origin checks, snapshot and command endpoints, static files.

The request logic lives in ``TowerApp.handle(method, raw_path, headers, body)``, a pure-ish function that
returns ``(status, headers, body)`` and needs no socket. ``_Handler`` is a thin ``http.server`` adapter
over it and ``make_server`` binds 127.0.0.1 and wires the two together.

Writes: the API writes only ``<repo>/commands/*.json`` (through ``commands.submit``), ``view.json``,
the saved quick filters (``views.json``, its copies in ``views-history/`` and ``views.v<N>.bak.json``),
the ``token`` file, and whatever ``disk.report`` caches. It never writes under FLOW3_HOME.

Commands are accepted only while a live orchestrator holds the repo (409 otherwise), and
``GET /api/command`` reports one command's lifecycle status. Paths outside /api and /assets that look like
app routes (no dot in the last segment) get index.html, so a reload on a client route works.
"""
from __future__ import annotations

import glob
import hmac
import json
import os
import re
import logging
import secrets
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union
from urllib.parse import parse_qs, urlsplit

from scripts.flow3 import hold as flow_hold
from scripts.flow3 import human_steps
from scripts.flow3 import inbox, tower_view
from scripts.flow3.paths import flow_home
from scripts.flow3.state import FlowDir
from scripts.workflow import check_queue

from . import (addplan, colors, commands, disk, feedback, heals, issue_links, lineup, needs, orchestrator, precedents,
               readmodel, reader, refs, splitstart, tickets, timeline, timings, views)
from . import flow3cli
from .paths import repo_dir, tower_home
from .store import LockBusy, UnreadableJson, atomic_write_json, locked, read_json, read_json_strict
from .supervisor import SupervisorError
from .util import exc_line, one_line
from scripts.workflow.repo_identity import config_home

log = logging.getLogger("tower")

Response = Tuple[int, Dict[str, str], bytes]
PathArg = Union[str, "os.PathLike[str]", None]

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DIST = REPO_ROOT / "tower-web" / "dist"
MAX_BODY = 1 << 20  # 1 MiB
# A served asset name: no '/', no backslash, no '%', no leading dot, no '..'.
_ASSET_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]*$")
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,128}$")
_TYPES = {
    ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".html": "text/html; charset=utf-8",
    ".json": "application/json", ".map": "application/json", ".svg": "image/svg+xml",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".ico": "image/x-icon", ".webp": "image/webp", ".woff": "font/woff", ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}
MISSING_DIST_PAGE = b"Tower web app is not built: run `npm run build` in tower-web, then reload."
# A repo with any of these cannot be removed (an unreadable flow might be a live one).
LIVE_STATUSES = frozenset({"running", "waiting_human", "merge_gate", "unreadable"})
OPEN_STATUSES = frozenset({"pending", "running"})
ENRICH_LIMIT = 3  # Enrichment (similar decisions) is capped at each repo's first 3 entries; also needs.queue's top.
# Card.tsx's muted line repeats this number; tests/test_tower_server_extra.py checks they agree.
# Entries with these statuses have no cards to enrich, so they do not use an enrichment slot.
_NO_ENRICH_STATUSES = frozenset({"launch_failed", "ready_to_close"})


def _is_damaged(path: Path, *dict_keys: str) -> bool:
    """True when ``path`` exists but is not a readable UTF-8 JSON object, or one of ``dict_keys`` is in it and is
    not an object. A missing file is not damaged. Reads only, never raises."""
    try:
        doc = json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RecursionError):  # UnicodeDecodeError and JSONDecodeError are ValueErrors
        return True
    return not isinstance(doc, dict) or any(k in doc and not isinstance(doc[k], dict) for k in dict_keys)


def _file_errors(home: Path, repos: List[str]) -> List[Dict[str, Any]]:
    """Tower's own settings files that exist and cannot be read, each with the sentence the page shows."""
    out: List[Dict[str, Any]] = []
    path = home / "view.json"
    if _is_damaged(path, "repos"):
        out.append({"name": "view.json", "path": str(path), "repo": None,
                    "message": "Tower can't read its view settings (view.json), so they are shown with defaults."})
    for repo in repos:
        path = home / repo / "control.json"
        if _is_damaged(path):
            out.append({"name": "control.json", "path": str(path), "repo": repo,
                        "message": "The pause setting for %s can't be read (control.json). "
                                   "Tower starts no new tickets for it until the file is fixed." % repo})
    return out


def _real_dir(value: Any) -> Optional[str]:
    """``value`` when it is the absolute path of a directory that exists, else None."""
    if isinstance(value, (str, Path)) and os.path.isabs(value) and os.path.isdir(value):
        return str(value)
    return None


def _known_paths(home: Path, roots: Mapping[str, Any], flows: Mapping[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """The folders a copied command may ``cd`` to; a folder that is not there is left out.

    A ticket's folder is the worktree of its newest readable flow whose worktree still exists.
    """
    out: Dict[str, Any] = {"repos": {}, "tickets": {}}
    for key, value in (("tower_home", home), ("helpers", REPO_ROOT)):
        folder = _real_dir(value)
        if folder is not None:
            out[key] = folder
    for repo, root in roots.items():
        folder = _real_dir(root)
        if folder is not None:
            out["repos"][repo] = folder
    for repo, rows in flows.items():
        found: Dict[str, str] = {}
        readable = [r for r in rows if r.get("status") != "unreadable" and isinstance(r.get("issue"), int)]
        # Oldest first, so the newest one is written last: the same (created, name) order as elsewhere in Tower.
        for row in sorted(readable, key=lambda r: (str(r.get("created") or ""), str(r.get("name") or ""))):
            folder = _real_dir(row.get("worktree"))
            if folder is not None:
                found[str(row["issue"])] = folder
        if found:
            out["tickets"][repo] = found
    return out


def _link_infos(rows: List[Dict[str, Any]], flows: List[Dict[str, Any]]) -> Callable[[int], Dict[str, Any]]:
    """issue -> ``{issue, title, stage, has_flow, flow}`` for showing a linked ticket (#785).

    A done flow wins over any other flow of the issue, else the newest. ``stage`` is the flow's stage, else the
    registry state, else None. ``flow`` is the flow's directory name (for the page link).
    """
    best: Dict[int, Dict[str, Any]] = {}
    for f in sorted(flows, key=lambda f: (f.get("status") == "done", str(f.get("created") or ""))):
        n = f.get("issue")
        if isinstance(n, int) and f.get("name"):
            best[n] = f
    held = {t.get("issue"): t for t in rows if t.get("state") != "removed"}

    def info(n: int) -> Dict[str, Any]:
        flow = best.get(n)
        ticket = held.get(n) or {}
        return {"issue": n, "title": ticket.get("title") or (flow or {}).get("title") or None,
                "stage": (flow.get("stage") if flow else ticket.get("state")) or None,
                "has_flow": flow is not None, "flow": flow.get("name") if flow else None}

    return info


def _with_links(repo: str, rows: List[Dict[str, Any]], flows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Copies of ``rows`` with ``requires`` as ``[{issue, met, why, queued, source, label}]``, ``required_by``,
    ``related``, ``kind`` and ``epic`` (the epics requiring the ticket, or None). Each ``requires`` entry also has
    ``title``, ``stage``, ``has_flow`` and ``flow``; ``required_by_links`` and ``related_links`` carry the same.

    Issue states come from the orchestrator's saved lookup; the server never asks GitHub (#783).
    """
    states = orchestrator.saved_issue_states(repo)
    merged, unverified, strict = orchestrator.saved_merge_evidence(repo)
    reverse = tickets.required_by(rows)
    epics = tickets.epic_labels(rows)
    queued = {t.get("issue") for t in rows if t.get("state") != "removed"}
    info = _link_infos(rows, flows)
    out = []
    for t in rows:
        row = dict(t)
        reqs = [n for n in (t.get("requires") or []) if isinstance(n, int)]
        row["requires"] = tickets.requirement_status(reqs, flows, states, rows=rows, merged=merged,
                                                    unverified=unverified, strict=strict)
        origins = t.get("requires_source")
        for link in row["requires"]:
            n = link["issue"]
            link.update(info(n))
            link["queued"] = n in queued
            link["source"] = origins.get(str(n)) if isinstance(origins, dict) else None
            unqueued_open = link["why"] in ("open", "unknown") and n not in queued
            link["label"] = "requires #%d, not queued" % n if unqueued_open else None
        issue = t.get("issue")
        row["required_by"] = reverse.get(issue, []) if isinstance(issue, int) else []
        row["related"] = [n for n in (t.get("related") or []) if isinstance(n, int)]
        row["required_by_links"] = [info(n) for n in row["required_by"]]
        row["related_links"] = [info(n) for n in row["related"]]
        row["kind"] = t.get("kind")
        row["epic"] = epics.get(issue) if isinstance(issue, int) else None
        out.append(row)
    return out


def _mark_held_tickets(repo: str, rows: List[Dict[str, Any]], flows: List[Dict[str, Any]],
                       holds: List[Dict[str, Any]]) -> None:
    """Give each ticket row the `held_by` its flow row would carry; a finished ticket has none. An epic ticket
    also carries the hold placed on the epic itself."""
    covering = reader.hold_cover(repo)
    done = {f.get("issue") for f in flows if f.get("status") == "done"}
    for row in rows:
        issue = row.get("issue")
        if row.get("state") in ("done", "removed") or (issue in done and row.get("state") != "queued"):
            row["held_by"] = []
            continue
        skipped = inbox.not_restarted(repo, issue) if isinstance(issue, int) else None
        if skipped is not None:
            row["shutdown_skip"] = skipped
        held = covering(issue)
        if row.get("kind") == "epic":
            held += [h for h in holds if h.get("scope") == "epic" and h.get("target") == issue and h not in held]
        row["held_by"] = held


def _attach_split_cards(repo: str, raw_rows: List[Dict[str, Any]], flows: List[Dict[str, Any]],
                        out_rows: List[Dict[str, Any]]) -> None:
    """Set ``split`` on each flow row whose ``split_into`` is non-empty: its split card, or None.

    The card is built from the raw ticket rows and the flows; the saved issue states are read once per repo, and
    the flow dirs are scanned once per repo (the parent to finished-split flow map is built on the first split row).
    A failure on one row logs one warning and leaves that row's card None.
    """
    states: Optional[Dict[int, str]] = None
    evidence: Dict[str, Any] = {}
    flow_map: Optional[Dict[int, FlowDir]] = None
    for row in out_rows:
        if not row.get("split_into"):
            continue
        issue = row.get("issue")
        if not isinstance(issue, int):
            row["split"] = None
            continue
        try:
            if states is None:
                merged, unverified, strict = orchestrator.saved_merge_evidence(repo)
                evidence = {"rows": raw_rows, "merged": merged, "unverified": unverified, "strict": strict}
                states = orchestrator.saved_issue_states(repo)
            if flow_map is None:
                flow_map = splitstart.split_flow_map(repo)
            fd = flow_map.get(issue)
            card = None if fd is None else splitstart.card_for_flow(repo, issue, fd, raw_rows, flows,
                                                                       states, evidence)
            row["split"] = card if card is not None and card.get("flow") == row.get("name") else None
        except Exception as exc:
            log.warning("tower: split card for #%s in %s failed: %s", issue, repo, exc_line(exc))
            row["split"] = None


def _flow_running(repo: str, row: Mapping[str, Any]) -> bool:
    """Whether a flow row is executing, by the same rule `flow3 hold` uses. Writes nothing."""
    name = str(row.get("name") or "")
    if not name:
        return False
    return inbox.is_busy(FlowDir(flow_home() / repo / name), str(row.get("status") or "unreadable"))


class ApiError(Exception):
    """An API failure with its HTTP status and a one-line message."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _one_line(text: str) -> str:
    return one_line(text)


def _json_response(status: int, data: Any) -> Response:
    body = json.dumps(data).encode("utf-8")
    return status, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff"}, body


def _error(status: int, message: str) -> Response:
    # 1000, not the default 300: the control.json message names a path and ends with its consequence.
    return _json_response(status, {"error": one_line(message, 1000)})


def _not_found_page() -> Response:
    return _error(404, "not found")


def _read_token(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def ensure_token(home: Path) -> str:
    """Return the token in ``home/token``, creating it (mode 0600) on first use.

    Two processes starting at once agree on one token: the new token is published with ``os.link``,
    which fails if the file already exists, and the loser reads the winner's token.
    """
    home.mkdir(parents=True, exist_ok=True)
    path = home / "token"
    existing = _read_token(path)
    if existing:
        os.chmod(path, 0o600)
        return existing
    token = secrets.token_urlsafe(32)
    tmp = home / (".token.%d.%s.tmp" % (os.getpid(), secrets.token_hex(4)))
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            os.write(fd, (token + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(tmp, 0o600)
        try:
            os.link(tmp, path)
        except FileExistsError:
            winner = _read_token(path)
            if winner:
                return winner
            os.replace(tmp, path)  # an empty token file: take it over
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    return token


def list_assets(dist: Path) -> Dict[str, Path]:
    """The regular files directly in ``dist/assets`` whose names pass the strict pattern, by name."""
    out: Dict[str, Path] = {}
    try:
        children = list((dist / "assets").iterdir())
    except OSError:
        return out
    for child in children:
        name = child.name
        if _ASSET_RE.match(name) and ".." not in name and child.is_file() and not child.is_symlink():
            out[name] = child
    return out


class TowerApp:
    """Socket-free request handling. ``port`` must be the bound port (Host/Origin checks use it)."""

    # (repo, flow, reason) head-read failures already logged by this process; bounded, cleared when full.
    _WARNED_CAP = 512
    _warned: set = set()
    _warned_lock = threading.Lock()

    def __init__(self, port: int, dist_dir: PathArg = None, home: PathArg = None) -> None:
        self.port = int(port)
        self.home = Path(home) if home is not None else tower_home()
        self.token = ensure_token(self.home)
        self.dist = Path(dist_dir) if dist_dir is not None else DEFAULT_DIST
        index = self.dist / "index.html"
        self.index: Optional[Path] = index if index.is_file() else None
        self.assets = list_assets(self.dist)
        self._view_lock = threading.Lock()
        self._control_lock = threading.Lock()
        # Set by `up` (cli.py): True unless --live. The page shows a DRY RUN banner when true.
        self.dry_run = True
        # Set by `up`: starts and stops orchestrators from the page. None means the page can only read.
        self.supervisor: Any = None
        self._lineup = lineup.Lineup()
        # Duration of the previous snapshot build, in ms (None until the first build finishes).
        # Stored as (finished_at_perf_counter, ms) under _timing_lock so an older build never replaces a newer one.
        self._timing_lock = threading.Lock()
        self._last_snapshot: Optional[Tuple[float, float]] = None
        self._keys: Dict[str, str] = {}
        self._keys_at = -1e9
        self._keys_lock = threading.Lock()
        # The last bad view.json message logged, so a file that stays bad is logged once, not on every poll.
        self._logged_view_problem: Optional[str] = None

    # ---- checks -------------------------------------------------------------------------------
    def _allowed_hosts(self) -> Tuple[str, str]:
        return ("127.0.0.1:%d" % self.port, "localhost:%d" % self.port)

    def _check_host_origin(self, headers: Mapping[str, str]) -> None:
        if headers.get("host", "") not in self._allowed_hosts():
            raise ApiError(403, "Host not allowed")
        origin = headers.get("origin")
        if origin is not None and origin not in tuple("http://" + h for h in self._allowed_hosts()):
            raise ApiError(403, "Origin not allowed")

    def _check_token(self, headers: Mapping[str, str]) -> None:
        given = headers.get("x-tower-token", "")
        if not given or not hmac.compare_digest(given.encode("utf-8"), self.token.encode("utf-8")):
            raise ApiError(401, "missing or wrong X-Tower-Token")

    def known_repos(self) -> List[str]:
        names = set(reader.repos())
        try:
            for child in self.home.iterdir():
                if child.is_dir() and self._valid_name(child.name) and (child / "control.json").is_file():
                    names.add(child.name)
        except OSError:
            pass
        return sorted(n for n in names if self._valid_name(n))

    @staticmethod
    def _valid_name(name: str) -> bool:
        try:
            repo_dir(name)
        except ValueError:
            return False
        return not name.startswith(".")

    def _repo(self, value: Any) -> str:
        if not isinstance(value, str) or not self._valid_name(value):
            raise ApiError(400, "invalid repo")
        if value not in reader.repos() and not (self.home / value).is_dir():
            raise ApiError(400, "unknown repo: %s" % value)
        return value

    # ---- entry point --------------------------------------------------------------------------
    def handle(self, method: str, raw_path: str, headers: Mapping[str, str], body: bytes = b"") -> Response:
        """Answer one request. ``headers`` may use any case. Never raises."""
        hdrs = {str(k).lower(): str(v) for k, v in headers.items()}
        parts = urlsplit(raw_path)
        path = parts.path
        try:
            if path == "/api" or path.startswith("/api/"):
                self._check_host_origin(hdrs)
                self._check_token(hdrs)
                return self._api(method.upper(), path, parse_qs(parts.query, keep_blank_values=True), body)
            # urlsplit reads "//x/y" as netloc "x"; route static requests on the raw path instead.
            return self._static(method.upper(), raw_path.split("?", 1)[0].split("#", 1)[0])
        except ApiError as exc:
            return _error(exc.status, exc.message)
        except Exception as exc:  # one bad request must not kill the server
            return _error(500, "internal error: %s" % type(exc).__name__)

    # ---- static -------------------------------------------------------------------------------
    def _static(self, method: str, path: str) -> Response:
        if method not in ("GET", "HEAD"):
            return _not_found_page()
        if path == "/" or self._is_app_route(path):
            if self.index is None:
                return 503, {"Content-Type": "text/plain; charset=utf-8"}, MISSING_DIST_PAGE
            try:
                data = self.index.read_bytes()
            except OSError:
                return _not_found_page()
            return 200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}, data
        prefix = "/assets/"
        if path.startswith(prefix):
            name = path[len(prefix):]
            file = self.assets.get(name) if _ASSET_RE.match(name) else None
            if file is not None:
                try:
                    data = file.read_bytes()
                except OSError:
                    return _not_found_page()
                ctype = _TYPES.get(file.suffix.lower(), "application/octet-stream")
                return 200, {"Content-Type": ctype, "X-Content-Type-Options": "nosniff"}, data
        return _not_found_page()

    @staticmethod
    def _is_app_route(path: str) -> bool:
        """A client-side route (served index.html): not /api or /assets, and no dot in the last segment."""
        if path.startswith("/assets/") or path == "/assets" or not path.startswith("/"):
            return False
        if "%" in path or "\\" in path or "//" in path:
            return False
        segments = path.strip("/").split("/")
        if any(seg.startswith(".") for seg in segments):  # dotfiles, ".", ".."
            return False
        return "." not in segments[-1]

    # ---- api ----------------------------------------------------------------------------------
    def _api(self, method: str, path: str, query: Dict[str, List[str]], body: bytes) -> Response:
        gets: Dict[str, Callable[[Dict[str, List[str]]], Any]] = {
            "/api/snapshot": self.snapshot, "/api/precedents": self._precedents, "/api/timeline": self._timeline,
            "/api/receipt": self._receipt, "/api/flow": self._flow, "/api/flow-log": self._flow_log, "/api/disk": self._disk,
            "/api/check-queue": self._check_queue, "/api/check-queue/limits": self._check_limits,
            "/api/command": self._command_status, "/api/merge-gate": self._merge_gate,
            "/api/ref": self._ref, "/api/hold-preview": self._hold_preview,
            "/api/step-prompt": self._step_prompt, "/api/views": self._views}
        posts: Dict[str, Callable[[Dict[str, Any]], Any]] = {
            "/api/command": self._command, "/api/view": self._view, "/api/orchestrator": self._orchestrator,
            "/api/repo": self._register_repo, "/api/repo/remove": self._remove_repo, "/api/add-plan": self._add_plan,
            "/api/check-queue/move": self._check_move, "/api/check-queue/limit": self._check_limit,
            "/api/card-feedback": self._card_feedback, "/api/views": self._change_views}
        if method == "GET" and path in gets:
            return _json_response(200, gets[path](query))
        if method == "POST" and path in posts:
            return _json_response(200, posts[path](self._body(body)))
        if path in gets:
            raise ApiError(405, "use GET")
        if path in posts:
            raise ApiError(405, "use POST")
        raise ApiError(404, "no such endpoint")

    @staticmethod
    def _body(body: bytes) -> Dict[str, Any]:
        if len(body) > MAX_BODY:
            raise ApiError(400, "body too large")
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "body is not JSON") from None
        if not isinstance(data, dict):
            raise ApiError(400, "body must be a JSON object")
        return data

    @staticmethod
    def _param(query: Dict[str, List[str]], name: str) -> str:
        values = query.get(name) or []
        if len(values) != 1 or not values[0]:
            raise ApiError(400, "missing parameter: %s" % name)
        return values[0]

    def _load_view(self) -> Dict[str, Any]:
        """view.json, read strictly, for a read-change-write. A missing file is empty; a bad one raises
        UnreadableJson so it is never overwritten. An object without `repos` gets an empty one."""
        path = self.home / "view.json"
        doc = read_json_strict(path, {"repos": {}}, dict)
        if "repos" not in doc:
            doc["repos"] = {}
        if not isinstance(doc["repos"], dict):
            raise UnreadableJson(path)
        return doc

    def _view_doc(self) -> Dict[str, Any]:
        """view.json for display only (lenient). Never use this before a write: use _load_view()."""
        try:
            view = self._load_view()
        except UnreadableJson as exc:
            text = str(exc)
            if text != self._logged_view_problem:  # once per distinct problem, not on every poll
                self._logged_view_problem = text
                log.warning("tower: %s", text)
            return {"repos": {}}
        self._logged_view_problem = None
        return view

    def snapshot(self, _query: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
        start = timings.clock()
        now = datetime.now(timezone.utc)
        repos = self.known_repos()
        view = self._view_doc()
        snaps: Dict[str, Dict[str, Any]] = {}
        ticket_rows: Dict[str, List[Dict[str, Any]]] = {}
        flows: Dict[str, List[Dict[str, Any]]] = {}
        by_status: Dict[str, int] = {}
        repo_errors: Dict[str, str] = {}
        measured: List[Tuple[str, float, Optional[int]]] = []
        for repo in repos:
            repo_t0 = timings.clock()
            try:  # one repo's bad state must not take the whole board down
                snap = reader.snapshot(repo)
                # The saved issue states (never a GitHub call here): Needs you leaves finished work out (#1394).
                snap["issue_states"] = orchestrator.saved_issue_states(repo)
                raw_rows = [t for t in tickets.load(repo) if isinstance(t, dict)]
                rows = _with_links(repo, raw_rows, snap.get("flows") or [])
                by_issue = {t.get("issue"): t for t in rows}
                epics = tickets.epic_labels(rows)
                out_rows = []
                for flow in snap.get("flows") or []:
                    row = dict(flow)
                    row["worktree"] = reader.worktree_path(row)
                    ticket = by_issue.get(row.get("issue")) or {}
                    prio = ticket.get("priority")
                    row["priority"] = tickets.PRIORITY_DEFAULT if prio is None else prio
                    row["epic"] = epics.get(row.get("issue") or 0)
                    row["in_state_secs"] = round(timeline.in_state_secs(repo, row, now), 1)
                    row["stale"] = bool(timeline.is_stale(row, now, None))
                    out_rows.append(row)
                _attach_split_cards(repo, raw_rows, snap.get("flows") or [], out_rows)
                _mark_held_tickets(repo, rows, out_rows, snap.get("holds") or [])
            except Exception as exc:
                log.warning("tower: snapshot of %s failed: %s", repo, exc_line(exc))
                repo_errors[repo] = exc_line(exc)
                snaps[repo], ticket_rows[repo], flows[repo] = {"repo": repo, "flows": []}, [], []
                measured.append((repo, timings.elapsed_ms(repo_t0, timings.clock()), None))
                continue
            snaps[repo], ticket_rows[repo], flows[repo] = snap, rows, out_rows
            live_flows = sum(1 for r in out_rows if r.get("status") != "unreadable")
            measured.append((repo, timings.elapsed_ms(repo_t0, timings.clock()), live_flows))
            for row in out_rows:
                status = str(row.get("status") or "")
                by_status[status] = by_status.get(status, 0) + 1
        healed = {repo: heals.overlay(repo, snap, now) for repo, snap in snaps.items()}  # never raises
        # Ticket read model (readmodel.ticket_read_model): the fields each ticket row carries for the board and the
        # Needs you page (registry_state, ticket_state, needs_you, held, blocked, blocking, priority_reason, ...).
        # needs.waiting_items is the one definition of what waits on the human (statuses waiting_human, merge_gate,
        # stopped, launch_failed, ready_to_close, human_steps; kinds decision, merge, problem, information, your_steps).
        # Each repo's model is
        # computed whole from the same healed snapshot needs.queue reads (one rule, one input), and only then copied
        # onto its rows; a failing repo keeps today's keys. Hidden repos (`view`) still get values.
        for repo in repos:
            if repo in repo_errors:
                continue
            try:
                waiting = needs.waiting_issues(healed[repo], ticket_rows[repo])
                model = readmodel.ticket_read_model(ticket_rows[repo], flows[repo], waiting)
            except Exception as exc:
                log.warning("tower: ticket read model of %s failed: %s", repo, exc_line(exc))
                continue
            for row in ticket_rows[repo]:
                issue = row.get("issue")
                entry = model.get(issue) if isinstance(issue, int) else None
                if entry is not None:
                    row.update(entry)
        # An empty view: every repo's entries are sent, and each browser window filters them (tower-web windowView.ts).
        queue = needs.queue(healed, ticket_rows, {"repos": {}}, now, top=ENRICH_LIMIT, with_entries=True)
        # Per repo, only entries that take an enrichment slot (not failed launches or ready epics) are counted.
        enriched_slots: Dict[Any, int] = {}
        for entry in queue.get("entries") or []:
            repo = entry.get("repo")
            takes_slot = entry.get("status") not in _NO_ENRICH_STATUSES
            if takes_slot and enriched_slots.get(repo, 0) < ENRICH_LIMIT:
                enriched_slots[repo] = enriched_slots.get(repo, 0) + 1
                entry["cards"] = [dict(card, similar=precedents.similar(repo, card, now=now))
                                  for card in entry.get("cards") or [] if isinstance(card, dict)]
                entry["enriched"] = True
            else:
                entry["cards"] = [dict(card, similar=[]) for card in entry.get("cards") or [] if isinstance(card, dict)]
                entry["enriched"] = False
        rest = queue.get("rest") or {}
        counts = {
            "flows": sum(len(v) for v in flows.values()),
            "by_status": by_status,
            "needs_top": len(queue.get("top") or []),
            "needs_rest": sum(n for kinds in rest.values() for n in kinds.values()),
            "needs_finished": len(queue.get("finished") or []),
            "needs_waiting": len(queue.get("waiting") or []),
            "stale": sum(1 for rs in flows.values() for r in rs if r.get("stale")),
        }
        paused: Dict[str, bool] = {}
        orchestrators: Dict[str, Dict[str, Any]] = {}
        recent: Dict[str, List[Dict[str, Any]]] = {}
        for repo in repos:
            try:  # strict, so a bad file is not warned on every poll; control_problem() below shows it
                control = read_json_strict(self.home / repo / "control.json", {}, dict)
            except (OSError, UnreadableJson):
                control = {}
            paused[repo] = bool(control.get("paused")) if isinstance(control, dict) else False
            root = control.get("repo_root") if isinstance(control, dict) else None
            orchestrators[repo] = dict(orchestrator.liveness(repo),
                                       repo_root=root,
                                       root_exists=Path(root).is_dir() if isinstance(root, str) and root else None,
                                       suggested_root=self._suggest_root(repo),
                                       controllable=self.supervisor is not None)
            problem = orchestrator.control_problem(repo)  # shown whether or not the orchestrator runs; nothing written
            if problem is not None:
                orchestrators[repo]["last_error"] = problem
            try:
                recent[repo] = commands.recent(repo, 20)
            except Exception as exc:
                repo_errors.setdefault(repo, exc_line(exc))
                recent[repo] = []
        # R6: colours are normalised or stripped in the view copy, never written back
        view_copy: Dict[str, Any] = dict(view)
        view_copy["repos"] = {}
        for repo, entry in view.get("repos", {}).items():
            if isinstance(entry, dict):
                entry_copy = dict(entry)
                if "color" in entry_copy:
                    valid = colors.valid_color(entry_copy.get("color"))
                    if valid is None:
                        entry_copy.pop("color")
                    else:
                        entry_copy["color"] = valid
                view_copy["repos"][repo] = entry_copy
            else:
                view_copy["repos"][repo] = entry
        # Compute repo_meta
        try:
            cfg_home = config_home()
        except Exception as exc:  # issue links fail closed (plain #N), but say why
            log.warning("tower: config home for issue links failed: %s", exc_line(exc))
            cfg_home = None
        repo_meta = {}
        for repo in repos:
            view_entry = view_copy.get("repos", {}).get(repo)
            view_color = view_entry.get("color") if isinstance(view_entry, dict) else None
            repo_meta[repo] = {
                "color": colors.valid_color(view_color),
                "issue_url_base": issue_links.issue_url_base(repo, cfg_home),
            }
        repo_timings: Dict[str, Dict[str, Any]] = {}
        for repo in repos:
            t = timings.latest_tick(repo)
            alive = bool(orchestrators[repo].get("alive"))
            poll_secs = t["poll_secs"]
            repo_timings[repo] = {
                "tick_ms": t["tick_ms"],
                "read_ms": t["read_ms"],
                "poll_secs": poll_secs,
                "threshold_ms": timings.threshold_ms(poll_secs),
                "slow": bool(alive) and timings.slow(t["read_ms"], poll_secs),
            }
        with self._timing_lock:
            previous = self._last_snapshot
        timing_doc = {"snapshot_ms": previous[1] if previous is not None else None, "repos": repo_timings}
        result = {"repos": repos, "view": view_copy, "flows": flows, "needs": queue, "counts": counts,
                  "tickets": ticket_rows, "paused": paused, "dry_run": bool(self.dry_run),
                  "orchestrators": orchestrators, "commands": recent, "repo_errors": repo_errors,
                  "repo_meta": repo_meta, "timings": timing_doc,
                  "holds": {repo: snaps[repo].get("holds", []) for repo in repos},
                  "paths": _known_paths(self.home, {r: orchestrators[r]["repo_root"] for r in repos}, flows),
                  "file_errors": _file_errors(self.home, repos)}
        finished = timings.clock()
        with self._timing_lock:
            if self._last_snapshot is None or finished > self._last_snapshot[0]:
                self._last_snapshot = (finished, timings.elapsed_ms(start, finished))
        for repo, repo_ms, flow_count in measured:
            timings.record(repo, timings.KIND_SNAPSHOT, repo_ms, flow_count)
        return result

    @staticmethod
    def _head_of(repo: str, flow_name: Any, flows: Dict[str, List[Dict[str, Any]]],
                 cache: Dict[Tuple[str, str], Optional[str]]) -> Optional[str]:
        """The HEAD commit of a flow's worktree, served to the flow detail drawer only (or None).

        Merge-gate entries in the snapshot do not call this; they take their head from needs.queue.
        """
        name = str(flow_name or "")
        if (repo, name) in cache:
            return cache[(repo, name)]
        head: Optional[str] = None
        row = next((r for r in flows.get(repo) or [] if r.get("name") == name), None)
        wt = row.get("worktree") if row else None
        if isinstance(wt, str) and wt:
            reason: Optional[str] = None
            try:
                proc = subprocess.run(["git", "-C", wt, "rev-parse", "HEAD"], capture_output=True, text=True,
                                      timeout=5, check=False)
                out = proc.stdout.strip()
                if proc.returncode != 0:
                    reason = "git exited %s" % proc.returncode
                elif re.match(r"^[0-9a-f]{7,64}$", out):
                    head = out
                else:
                    reason = "not a commit sha: %s" % out[:40]
            except OSError as exc:
                reason = "git failed: %s" % exc
            except subprocess.TimeoutExpired:
                reason = "git timed out"
            if reason is not None:
                key = (repo, name, reason)
                with TowerApp._warned_lock:
                    if key not in TowerApp._warned:
                        if len(TowerApp._warned) >= TowerApp._WARNED_CAP:
                            TowerApp._warned.clear()
                        TowerApp._warned.add(key)
                        log.warning("tower: %s: cannot read the head of flow %s: %s", repo, name, reason)
        cache[(repo, name)] = head
        return head

    def _check_queue(self, _query: Dict[str, List[str]]) -> Any:
        """The live check queue as a list of tickets (running first, then waiting), joined to flows. Read-only."""
        return self._lineup.get(self.known_repos(), self._repo_for_key)

    def _repo_roots(self) -> Dict[str, str]:
        """Tower repo name -> the checkout its orchestrator was started on (from control.json)."""
        out: Dict[str, str] = {}
        for repo in self.known_repos():
            try:  # strict: a bad file is warned about once per distinct problem, not on every call
                control = read_json_strict(self.home / repo / "control.json", {}, dict)
            except UnreadableJson:
                continue
            root = control.get("repo_root") if isinstance(control, dict) else None
            if isinstance(root, str) and root:
                out[repo] = root
        return out

    def _repo_for_key(self, key: str) -> Optional[str]:
        """The Tower repo whose checkout owns check queue ``key``, or None. Cached briefly (it runs git)."""
        now = time.monotonic()
        with self._keys_lock:
            if now - self._keys_at > 30.0:
                keys: Dict[str, str] = {}
                for repo, root in self._repo_roots().items():
                    k = check_queue.queue_key(Path(root))
                    if k is not None:  # every lane of the repo is its own queue key
                        for lane in check_queue.LANES:
                            keys.setdefault(check_queue.lane_key(k, lane), repo)
                self._keys, self._keys_at = keys, now
            return self._keys.get(key)

    def _check_limits(self, _query: Dict[str, List[str]]) -> Any:
        """The concurrency limit of every repo Tower has a checkout for, and whether Tower may change it."""
        out: List[Dict[str, Any]] = []
        for repo, root in self._repo_roots().items():
            st = check_queue.limit_state(Path(root))
            out.append({"repo": repo, "value": st.value, "source": st.source, "editable": st.editable,
                        "reason": st.reason, "min": 0, "max": commands.CHECK_LIMIT_MAX})
        return out

    def _submit(self, repo: str, kind: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            commands.validate(kind, payload)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        if not orchestrator.liveness(repo)["alive"]:
            raise ApiError(409, "no orchestrator running for %s" % repo)
        try:
            cid = commands.submit(repo, kind, payload)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        return {"id": cid, "repo": repo}

    def _check_move(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Queue a move of one waiting check as a command; the repo is the one whose checkout owns the queue key."""
        payload = {k: data.get(k) for k in ("key", "ticket", "enqueued", "to")}
        key = payload["key"]
        if not isinstance(key, str):
            raise ApiError(400, "check_move: key must be a queue key")
        with self._keys_lock:
            self._keys_at = -1e9  # a move acts on what the page showed: look the owner up fresh
        repo = self._repo_for_key(key)
        if repo is None:
            raise ApiError(404, "no Tower repo owns check queue %s" % key)
        return self._submit(repo, "check_move", payload)

    def _check_limit(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Queue a change of one repo's per-repo check limit as a command."""
        return self._submit(self._repo(data.get("repo")), "check_limit", {"value": data.get("value")})

    def _ref(self, query: Dict[str, List[str]]) -> Any:
        """Where ``<target>#<number>`` on a card of ``repo`` points, or ``{"ref": null}``. Read-only."""
        repo = self._repo(self._param(query, "repo"))
        number = self._param(query, "number")
        if not re.fullmatch(r"[1-9][0-9]{0,6}", number):
            raise ApiError(400, "invalid number")
        target = (query.get("target") or [""])[0]
        return {"ref": refs.lookup(repo, target, int(number), config_home())}

    def _hold_preview(self, query: Dict[str, List[str]]) -> Any:
        """What a hold at (scope, target) would park, and the hold already there. Read-only; writes nothing."""
        repo = self._repo(self._param(query, "repo"))
        scope = self._param(query, "scope")
        if scope not in ("ticket", "epic", "repo"):
            raise ApiError(400, "scope must be ticket, epic or repo")
        raw = (query.get("target") or [""])[0]
        target: Optional[int] = None
        if scope == "repo":
            if raw:
                raise ApiError(400, "a repo hold takes no target")
        else:
            if not re.fullmatch(r"[1-9][0-9]{0,8}", raw):
                raise ApiError(400, "target must be a positive issue number")
            target = int(raw)
        try:
            issues = flow_hold.covered(repo, scope, target)
        except ValueError as exc:
            raise ApiError(400, _one_line(str(exc))) from None
        by_issue: Dict[Any, Dict[str, Any]] = {}
        newest = sorted(reader.snapshot(repo).get("flows") or [],
                        key=lambda f: (str(f.get("created") or ""), str(f.get("name") or "")))
        for f in newest:
            if isinstance(f.get("issue"), int):
                by_issue[f["issue"]] = f
        titles = {t.get("issue"): t.get("title") for t in tickets.load(repo) if isinstance(t, dict)}
        active = flow_hold.active(repo)
        existing = next((h.to_dict() for h in active if h.scope == scope and h.target == target), None)
        covering = reader.hold_cover(repo)  # includes the wait to be restarted, as the rows' `held_by` does
        covers = []
        for issue in issues:
            row = by_issue.get(issue) or {}
            covers.append({"issue": issue, "title": row.get("title") or titles.get(issue),
                           "status": row.get("status"), "stage": row.get("stage"),
                           "running": _flow_running(repo, row),
                           "held_by": covering(issue)})
        return {"scope": scope, "target": target, "covers": covers, "existing": existing}

    def _precedents(self, query: Dict[str, List[str]]) -> Any:
        return precedents.load(self._repo(self._param(query, "repo")))

    def _timeline(self, query: Dict[str, List[str]]) -> Any:
        repo = self._repo(self._param(query, "repo"))
        return timeline.history(repo, self._param(query, "flow"))

    def _flow(self, query: Dict[str, List[str]]) -> Any:
        repo = self._repo(self._param(query, "repo"))
        name = self._param(query, "flow")
        try:
            detail = reader.flow_detail(repo, name)
        except reader.FlowDetailError as exc:
            raise ApiError(exc.status, exc.message) from None
        now = datetime.now(timezone.utc)
        all_rows = [t for t in tickets.load(repo) if isinstance(t, dict)]
        epic = tickets.epic_labels(all_rows).get(detail["issue"])
        required_by = tickets.required_by(all_rows).get(detail["issue"], [])
        held = any(t.get("issue") == detail["issue"] for t in all_rows)
        flows = reader.snapshot(repo).get("flows") or [] if held or required_by else []
        info = _link_infos(all_rows, flows)
        if held:
            all_rows = _with_links(repo, all_rows, flows)
        rows = [t for t in all_rows if t.get("issue") == detail["issue"]]
        ticket = rows[0] if rows else {}
        prio = ticket.get("priority")
        detail["priority"] = tickets.PRIORITY_DEFAULT if prio is None else prio
        detail["epic"] = epic
        try:  # the epic group the ticket shares rulings with (heals.group_of), for "make this a rule"
            group = heals.group_of(repo, detail["issue"])
        except Exception:
            group = None
        # A split group is not an epic: `epic rule` and `epic sweep` cannot act on it, so offer no rule action.
        detail["epic_group"] = int(group["epic"]) if group and not group.get("split") else None
        detail["requires"] = ticket.get("requires") or []
        detail["required_by"] = required_by  # also for a flow the registry holds no ticket for
        detail["related"] = ticket.get("related") or []
        detail["required_by_links"] = [info(n) for n in required_by]
        detail["related_links"] = ticket.get("related_links") or []
        detail["in_state_secs"] = round(timeline.in_state_secs(repo, detail, now), 1)
        detail["head"] = self._head_of(repo, name, {repo: [detail]}, {})
        detail["human_steps"] = self._steps_view(repo, name)
        return detail

    @staticmethod
    def _steps_view(repo: str, flow: str) -> Any:
        """The flow's human-steps view (no results, see human_steps.view), or None. A corrupt record is shown as
        an error line, never hidden: the gates already treat it as blocked."""
        try:
            return human_steps.view(FlowDir(reader._flow_path(repo, flow)))
        except human_steps.StepError as exc:
            return {"error": _one_line(str(exc))}

    def _step_prompt(self, query: Dict[str, List[str]]) -> Any:
        """The prompt for "Do it with Claude" on one step: flow3 `step prompt`, read-only. Returns {"prompt": ...}."""
        repo = self._repo(self._param(query, "repo"))
        issue = self._param(query, "issue")
        if not re.fullmatch(r"[1-9][0-9]{0,8}", issue):
            raise ApiError(400, "invalid issue")
        step = self._param(query, "step")
        if not human_steps.STEP_ID_RE.fullmatch(step):
            raise ApiError(400, "invalid step id")
        # Reading a prompt changes nothing, so it runs for real even when Tower is a dry run.
        res = flow3cli.Gateway(dry_run=False).step_prompt(repo, int(issue), step)
        if res.get("exit") != 0:
            raise ApiError(400, _one_line(str(res.get("stderr") or "no prompt for this step")))
        return {"prompt": str(res.get("stdout") or "")}

    def _merge_gate(self, query: Dict[str, List[str]]) -> Any:
        repo = self._repo(self._param(query, "repo"))
        name = self._param(query, "flow")
        try:
            recap = reader.merge_recap(repo, name)
        except reader.FlowDetailError as exc:
            raise ApiError(exc.status, exc.message)
        if isinstance(recap, dict):
            recap["human_steps"] = self._steps_view(repo, name)
        return recap

    def _flow_log(self, query: Dict[str, List[str]]) -> Any:
        repo = self._repo(self._param(query, "repo"))
        try:
            return reader.flow_check_log(repo, self._param(query, "flow"), self._param(query, "name"))
        except reader.FlowDetailError as exc:
            raise ApiError(exc.status, exc.message) from None

    def _receipt(self, query: Dict[str, List[str]]) -> Any:
        repo = self._repo(self._param(query, "repo"))
        rid = self._param(query, "id")
        if not _ID_RE.match(rid):
            raise ApiError(400, "invalid receipt id")
        data = read_json(repo_dir(repo) / "receipts" / ("%s.json" % rid), None)
        if data is None:
            raise ApiError(404, "no such receipt")
        return data

    def _disk(self, query: Dict[str, List[str]]) -> Any:
        repo = self._repo(self._param(query, "repo"))
        return disk.report(repo, reader.snapshot(repo).get("flows") or [])

    def _command_status(self, query: Dict[str, List[str]]) -> Any:
        repo = self._repo(self._param(query, "repo"))
        cid = self._param(query, "id")
        if not _ID_RE.match(cid):
            raise ApiError(400, "invalid command id")
        rec = commands.status(repo, cid)
        if rec is None:
            raise ApiError(404, "no such command")
        return rec

    def _command(self, data: Dict[str, Any]) -> Dict[str, Any]:
        repo = self._repo(data.get("repo"))
        kind: Any = data.get("kind")
        payload: Any = data.get("payload")
        try:
            commands.validate(kind, payload)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        if not orchestrator.liveness(repo)["alive"]:
            raise ApiError(409, "no orchestrator running for %s" % repo)
        try:
            cid = commands.submit(repo, kind, payload)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        return {"id": cid}

    def _card_feedback(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Keep one "This card isn't helping" note on this machine (#1395); never sent anywhere."""
        repo = self._repo(data.get("repo"))
        issue, kind = data.get("issue"), data.get("kind")
        if type(issue) is not int or issue <= 0:
            raise ApiError(400, "issue must be a positive integer")
        # question, merge_gate and stop are the older names, kept so saved notes read the same. The other three are the
        # card's real type (the client sends it as its entry status), so they are never filed as a stop.
        if kind not in ("question", "merge_gate", "stop", "human_steps", "launch_failed", "ready_to_close"):
            raise ApiError(400, "kind must be question, merge_gate, stop, human_steps, launch_failed or ready_to_close")
        try:
            feedback.append(repo, issue, kind, data.get("text"), data.get("entry"), home=self.home)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        return {"ok": True}

    def _add_plan(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """What adding an issue would bring along (``addplan.build``). Writes nothing."""
        repo = self._repo(data.get("repo"))
        issue, title = data.get("issue"), data.get("title")
        links = {key: data.get(key) or [] for key in ("requires", "related")}
        if type(issue) is not int or issue <= 0:
            raise ApiError(400, "issue must be a positive integer")
        for key, value in links.items():
            if not isinstance(value, list) or not all(type(n) is int and n > 0 for n in value):
                raise ApiError(400, "%s must be a list of issue numbers" % key)
        if title is not None and not isinstance(title, str):
            raise ApiError(400, "title must be a string")
        provider = addplan.provider_for(repo)
        if provider is None:
            raise ApiError(400, "no issue provider for %s" % repo)
        try:
            # No (or a null) priority means not given, so an untouched web add never overwrites (#1129 D6).
            return addplan.build(repo, issue, provider, title=title, priority=data.get("priority"),
                                 requires=links["requires"], related=links["related"])
        except ValueError as exc:
            raise ApiError(400, _one_line(str(exc))) from None

    @staticmethod
    def _suggest_root(repo: str) -> Optional[str]:
        """A checkout that probably belongs to ``repo``; the first directory found, in this order.

        ~/Repositories/<repo>/worktrees/main, ~/Repositories/<repo>-co/<repo>/worktrees/main,
        ~/Repositories/*/<repo>/worktrees/main (sorted, first match), then ~/Repositories/<repo>.
        A worktrees/main checkout beats the bare directory, which is only the repo's container.
        """
        base = Path.home() / "Repositories"
        cands: List[Path] = [base / repo / "worktrees" / "main", base / ("%s-co" % repo) / repo / "worktrees" / "main"]
        try:
            cands.extend(sorted(base.glob("*/%s/worktrees/main" % glob.escape(repo))))
        except OSError:
            pass
        cands.append(base / repo)
        for cand in cands:
            if cand.is_dir():
                return str(cand)
        return None

    def _register_repo(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Record a repo's checkout path in its control.json. Starts nothing; refused while it runs."""
        repo = data.get("repo")
        if not isinstance(repo, str) or not self._valid_name(repo):
            raise ApiError(400, "invalid repo")
        root = data.get("repo_root")
        if not isinstance(root, str) or not root.strip():
            raise ApiError(400, "repo_root must be a non-empty string")
        root = os.path.expanduser(root.strip())
        if not os.path.isabs(root):
            raise ApiError(400, "repo_root must be an absolute path: %s" % _one_line(root))
        if not os.path.isdir(root):
            raise ApiError(400, "repo_root is not a directory: %s" % _one_line(root))
        with self._control_lock:
            if orchestrator.liveness(repo)["alive"]:
                raise ApiError(409, "stop the orchestrator before changing its path")
            path = self.home / repo / "control.json"
            try:
                current = read_json_strict(path, {}, dict)
            except UnreadableJson as exc:
                raise ApiError(409, "Not saved: %s" % exc) from None
            doc = dict(current)
            doc["repo_root"] = root
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(path, doc)
        return {"ok": True, "repo": repo, "repo_root": root}

    def _remove_repo(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Take an idle repo off the board by moving its state aside; nothing is deleted.

        Refused while its orchestrator runs, a flow is live (or unreadable, so it might be) or a
        command is open. The folders go to ``$FLOW3_HOME/_removed/<repo>-<time>/{tower,flow3}``.
        """
        repo = data.get("repo")
        if not isinstance(repo, str) or not self._valid_name(repo):
            raise ApiError(400, "invalid repo")
        with self._control_lock:
            if repo not in self.known_repos():
                raise ApiError(400, "unknown repo: %s" % repo)
            tower_dir = self.home / repo
            # A name the reader skips ("slots", "tmp*", "_*") is not a repo folder under the flow3 home.
            flow_dir = reader._home() / repo if repo in reader.repos() else None
            busy = "stop the orchestrator for %s first" % repo
            if orchestrator.liveness(repo)["alive"]:
                raise ApiError(409, busy)
            try:
                # Held across the move so that no orchestrator can start in between.
                with locked(tower_dir / "orchestrator.lock", blocking=False):
                    flows = reader.snapshot(repo).get("flows") or []
                    if any(f.get("status") in LIVE_STATUSES for f in flows):
                        raise ApiError(409, "%s has live or unreadable flows" % repo)
                    if any(c.get("status") in OPEN_STATUSES for c in commands.recent(repo, 10 ** 6)):
                        raise ApiError(409, "%s has open commands" % repo)
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                    dest = reader._home() / "_removed" / ("%s-%s" % (repo, stamp))
                    dest.mkdir(parents=True)
                    if flow_dir is not None:
                        shutil.move(str(flow_dir), str(dest / "flow3"))
                    shutil.move(str(tower_dir), str(dest / "tower"))
            except LockBusy:
                raise ApiError(409, busy) from None
            except OSError as exc:
                raise ApiError(500, "could not remove %s: %s" % (repo, exc_line(exc))) from None
        return {"ok": True, "repo": repo, "moved_to": str(dest)}

    def _orchestrator(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Start or stop one repo's orchestrator. A repo Tower has not seen needs ``repo_root`` once."""
        if self.supervisor is None:
            raise ApiError(409, "this Tower process cannot start or stop orchestrators")
        repo = data.get("repo")
        if not isinstance(repo, str) or not self._valid_name(repo):
            raise ApiError(400, "invalid repo")
        action = data.get("action")
        if action not in ("start", "stop"):
            raise ApiError(400, "action must be start or stop")
        try:
            if action == "stop":
                self.supervisor.stop(repo)
            else:
                root = data.get("repo_root")
                if root is not None and not isinstance(root, str):
                    raise ApiError(400, "repo_root must be a string")
                if not root:
                    try:
                        control = read_json_strict(self.home / repo / "control.json", {}, dict)
                    except UnreadableJson as exc:
                        raise ApiError(409, orchestrator.control_problem_line(exc)) from None
                    root = control.get("repo_root")
                if not root:
                    raise ApiError(400, "repo_root is needed the first time a repo is started")
                self.supervisor.start(repo, root)
        except SupervisorError as exc:
            raise ApiError(409, str(exc)) from None
        return {"ok": True}

    def _view(self, data: Dict[str, Any]) -> Dict[str, Any]:
        repo = self._repo(data.get("repo"))
        has_shown = "shown" in data
        has_color = "color" in data
        if not has_shown and not has_color:
            raise ApiError(400, "shown or color is required")
        if has_shown and not isinstance(data["shown"], bool):
            raise ApiError(400, "shown must be a boolean")
        color_value = None
        if has_color:
            color_value = colors.valid_color(data["color"])
            if data["color"] is not None and color_value is None:
                raise ApiError(400, "color must be a palette name, #rrggbb or null")
        with self._view_lock:
            try:
                doc = self._load_view()
            except UnreadableJson as exc:
                raise ApiError(409, "Not saved: %s" % exc) from None
            entry = dict(doc["repos"].get(repo)) if isinstance(doc["repos"].get(repo), dict) else {}
            if has_shown:
                entry["shown"] = data["shown"]
            if has_color:
                if data["color"] is None:
                    entry.pop("color", None)
                else:
                    entry["color"] = color_value
            doc["repos"][repo] = entry
            atomic_write_json(self.home / "view.json", doc)
        return {"ok": True, "view": doc}

    def _views(self, _query: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
        """The saved quick filters. ``error`` says why the file could not be used. ``muted``, only while there is
        no file, is the repos ``view.json`` still hides from alerts and the inbox; the first save ends that."""
        saved = tower_view.read_views(self.home)
        out: Dict[str, Any] = {"state": saved.state, "filters": saved.filters}
        if saved.error is not None:
            out["error"] = saved.error
        if saved.state == "missing":
            out["muted"] = sorted(tower_view.hidden_repos(self.home))
        return out

    def _change_views(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Create, update, rename or delete one saved filter; the reply is every filter as it is now."""
        op = data.get("op")
        keys = {"create": {"name", "repos", "board", "needs"}, "update": {"id", "repos", "board", "needs"},
                "rename": {"id", "name"}, "delete": {"id"}}.get(op if isinstance(op, str) else "")
        if keys is None:
            raise ApiError(400, "op must be create, update, rename or delete")
        if set(data) != keys | {"op"}:
            raise ApiError(400, "%s takes exactly: %s" % (op, ", ".join(sorted(keys))))
        if "id" in keys and not isinstance(data["id"], str):
            raise ApiError(400, "id must be text")
        extra: Dict[str, Any] = {}
        try:
            if op == "create":
                extra["id"] = views.create(self.home, data["name"], data["repos"], data["board"], data["needs"])
            elif op == "update":
                views.update(self.home, data["id"], data["repos"], data["board"], data["needs"])
            elif op == "rename":
                views.rename(self.home, data["id"], data["name"])
            else:
                views.delete(self.home, data["id"])
        except views.InvalidFilter as exc:
            raise ApiError(400, str(exc)) from None
        except views.UnknownFilter as exc:
            raise ApiError(404, str(exc)) from None
        except views.ViewsConflict as exc:
            raise ApiError(409, str(exc)) from None
        except views.ViewsWriteFailed as exc:
            raise ApiError(500, str(exc)) from None
        return {**self._views(), **extra}


class _Handler(BaseHTTPRequestHandler):
    """Thin adapter: read the request, call TowerApp.handle, write the response."""

    server: "TowerServer"
    protocol_version = "HTTP/1.1"
    # Idle keep-alive sockets (a closed tab, a recycled browser connection) must not pin a thread forever.
    # The stdlib treats a timeout in handle_one_request as "close this connection".
    timeout = 60

    def _dispatch(self) -> None:
        body = b""
        length_raw = self.headers.get("Content-Length")
        if length_raw:
            try:
                length = int(length_raw)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                # The unread body would be parsed as the next request: drop the connection instead.
                self.close_connection = True
                status, hdrs, data = _error(400, "bad Content-Length")
                self._send((status, dict(hdrs, Connection="close"), data))
                return
            body = self.rfile.read(length)
        headers = {k: v for k, v in self.headers.items()}
        self._send(self.server.app.handle(self.command, self._raw_target(), headers, body))

    def _raw_target(self) -> str:
        """The request target exactly as sent. Python 3.12+ ``parse_request`` collapses a leading ``//``
        to ``/`` in ``self.path`` (gh-87389), which would turn ``//etc/passwd`` into the app route
        ``/etc/passwd``; TowerApp refuses ``//`` paths itself, so it must see the original."""
        words = str(getattr(self, "requestline", "")).split()
        return words[1] if len(words) == 3 else self.path

    def _send(self, resp: Response) -> None:
        status, headers, body = resp
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _dispatch

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - base class signature
        return


_CLIENT_GONE = (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)


class TowerServer(ThreadingHTTPServer):
    daemon_threads = True
    app: TowerApp
    _saved_home: Optional[Tuple[bool, Optional[str]]] = None

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A client that hangs up (reset, broken pipe) is not a server fault: say so in one line.
        Every other exception keeps the stdlib's full traceback."""
        exc = sys.exc_info()[1]
        if isinstance(exc, _CLIENT_GONE):
            host, port = client_address[0], client_address[1]
            print("tower: client %s:%s disconnected (%s)" % (host, port, type(exc).__name__),
                  file=sys.stderr, flush=True)
            return
        super().handle_error(request, client_address)

    def server_close(self) -> None:
        super().server_close()
        saved, self._saved_home = self._saved_home, None
        if saved is not None:  # put back the TOWER_HOME make_server replaced
            had, value = saved
            if had and value is not None:
                os.environ["TOWER_HOME"] = value
            else:
                os.environ.pop("TOWER_HOME", None)


def make_server(port: int = 0, dist_dir: PathArg = None, home: PathArg = None) -> TowerServer:
    """Bind 127.0.0.1:``port`` (0 = any free port) and return the server, not yet serving.

    When ``home`` is given it is exported as TOWER_HOME so every Tower module agrees on it; the previous
    value is restored by ``server_close``.
    """
    saved: Optional[Tuple[bool, Optional[str]]] = None
    if home is not None:
        saved = ("TOWER_HOME" in os.environ, os.environ.get("TOWER_HOME"))
        os.environ["TOWER_HOME"] = str(home)
    try:
        srv = TowerServer(("127.0.0.1", int(port)), _Handler)
    except BaseException:
        if saved is not None:
            if saved[0] and saved[1] is not None:
                os.environ["TOWER_HOME"] = saved[1]
            else:
                os.environ.pop("TOWER_HOME", None)
        raise
    srv._saved_home = saved
    try:
        srv.app = TowerApp(int(srv.server_address[1]), dist_dir=dist_dir, home=home)
    except BaseException:
        srv.server_close()
        raise
    return srv
