"""Tower's loopback API server: token, Host/Origin checks, snapshot and command endpoints, static files.

The request logic lives in ``TowerApp.handle(method, raw_path, headers, body)``, a pure-ish function that
returns ``(status, headers, body)`` and needs no socket. ``_Handler`` is a thin ``http.server`` adapter
over it and ``make_server`` binds 127.0.0.1 and wires the two together.

Writes: the API writes only ``<repo>/commands/*.json`` (through ``commands.submit``), ``view.json``,
the ``token`` file, and whatever ``disk.report`` caches. It never writes under FLOW3_HOME.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union
from urllib.parse import parse_qs, urlsplit

from . import commands, disk, needs, precedents, reader, tickets, timeline
from .paths import repo_dir, tower_home
from .store import atomic_write_json, read_json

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


class ApiError(Exception):
    """An API failure with its HTTP status and a one-line message."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _one_line(text: str) -> str:
    return " ".join(str(text).split())[:300] or "error"


def _json_response(status: int, data: Any) -> Response:
    body = json.dumps(data).encode("utf-8")
    return status, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff"}, body


def _error(status: int, message: str) -> Response:
    return _json_response(status, {"error": _one_line(message)})


def _not_found_page() -> Response:
    return _error(404, "not found")


def ensure_token(home: Path) -> str:
    """Return the token in ``home/token``, creating it (mode 0600) on first use."""
    home.mkdir(parents=True, exist_ok=True)
    path = home / "token"
    try:
        existing = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        existing = ""
    if existing:
        os.chmod(path, 0o600)
        return existing
    token = secrets.token_urlsafe(32)
    tmp = home / (".token.%d.tmp" % os.getpid())
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (token + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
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

    def __init__(self, port: int, dist_dir: PathArg = None, home: PathArg = None) -> None:
        self.port = int(port)
        self.home = Path(home) if home is not None else tower_home()
        self.token = ensure_token(self.home)
        self.dist = Path(dist_dir) if dist_dir is not None else DEFAULT_DIST
        index = self.dist / "index.html"
        self.index: Optional[Path] = index if index.is_file() else None
        self.assets = list_assets(self.dist)
        self._view_lock = threading.Lock()
        # Set by `up` (cli.py): True unless --live. The page shows a DRY RUN banner when true.
        self.dry_run = True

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
                if child.is_dir() and self._valid_name(child.name):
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
            return self._static(method.upper(), path)
        except ApiError as exc:
            return _error(exc.status, exc.message)
        except Exception as exc:  # one bad request must not kill the server
            return _error(500, "internal error: %s" % type(exc).__name__)

    # ---- static -------------------------------------------------------------------------------
    def _static(self, method: str, path: str) -> Response:
        if method not in ("GET", "HEAD"):
            return _not_found_page()
        if path == "/":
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

    # ---- api ----------------------------------------------------------------------------------
    def _api(self, method: str, path: str, query: Dict[str, List[str]], body: bytes) -> Response:
        gets: Dict[str, Callable[[Dict[str, List[str]]], Any]] = {"/api/snapshot": self.snapshot, "/api/precedents": self._precedents,
                "/api/timeline": self._timeline, "/api/receipt": self._receipt, "/api/disk": self._disk}
        posts: Dict[str, Callable[[Dict[str, Any]], Any]] = {"/api/command": self._command, "/api/view": self._view}
        if path in gets:
            if method != "GET":
                raise ApiError(405, "use GET")
            return _json_response(200, gets[path](query))
        if path in posts:
            if method != "POST":
                raise ApiError(405, "use POST")
            return _json_response(200, posts[path](self._body(body)))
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

    def _view_doc(self) -> Dict[str, Any]:
        doc = read_json(self.home / "view.json", None)
        if not isinstance(doc, dict) or not isinstance(doc.get("repos"), dict):
            return {"repos": {}}
        return doc

    def snapshot(self, _query: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        repos = self.known_repos()
        view = self._view_doc()
        snaps: Dict[str, Dict[str, Any]] = {}
        ticket_rows: Dict[str, List[Dict[str, Any]]] = {}
        flows: Dict[str, List[Dict[str, Any]]] = {}
        by_status: Dict[str, int] = {}
        for repo in repos:
            snap = reader.snapshot(repo)
            snaps[repo] = snap
            rows = [t for t in tickets.load(repo) if isinstance(t, dict)]
            ticket_rows[repo] = rows
            by_issue = {t.get("issue"): t for t in rows}
            out_rows = []
            for flow in snap.get("flows") or []:
                row = dict(flow)
                row["worktree"] = reader.worktree_path(row)
                ticket = by_issue.get(row.get("issue")) or {}
                row["priority"] = ticket.get("priority") or "normal"
                row["epic"] = ticket.get("epic")
                row["in_state_secs"] = round(timeline.in_state_secs(repo, row, now), 1)
                row["stale"] = bool(timeline.is_stale(row, now, None))
                out_rows.append(row)
                status = str(row.get("status") or "")
                by_status[status] = by_status.get(status, 0) + 1
            flows[repo] = out_rows
        queue = needs.queue(snaps, ticket_rows, view, now)
        for entry in queue.get("top") or []:
            repo = entry.get("repo")
            entry["cards"] = [dict(card, similar=precedents.similar(repo, card, now=now))
                              for card in entry.get("cards") or [] if isinstance(card, dict)]
        rest = queue.get("rest") or {}
        counts = {
            "flows": sum(len(v) for v in flows.values()),
            "by_status": by_status,
            "needs_top": len(queue.get("top") or []),
            "needs_rest": sum(n for kinds in rest.values() for n in kinds.values()),
            "stale": sum(1 for rs in flows.values() for r in rs if r.get("stale")),
        }
        paused: Dict[str, bool] = {}
        for repo in repos:
            control = read_json(self.home / repo / "control.json", default={})
            paused[repo] = bool(control.get("paused")) if isinstance(control, dict) else False
        return {"repos": repos, "view": view, "flows": flows, "needs": queue, "counts": counts,
                "tickets": ticket_rows, "paused": paused, "dry_run": bool(self.dry_run)}

    def _precedents(self, query: Dict[str, List[str]]) -> Any:
        return precedents.load(self._repo(self._param(query, "repo")))

    def _timeline(self, query: Dict[str, List[str]]) -> Any:
        repo = self._repo(self._param(query, "repo"))
        return timeline.history(repo, self._param(query, "flow"))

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

    def _command(self, data: Dict[str, Any]) -> Dict[str, Any]:
        repo = self._repo(data.get("repo"))
        kind: Any = data.get("kind")
        payload: Any = data.get("payload")
        try:
            commands.validate(kind, payload)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        try:
            cid = commands.submit(repo, kind, payload)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None
        return {"id": cid}

    def _view(self, data: Dict[str, Any]) -> Dict[str, Any]:
        repo = self._repo(data.get("repo"))
        shown = data.get("shown")
        if not isinstance(shown, bool):
            raise ApiError(400, "shown must be a boolean")
        with self._view_lock:
            doc = self._view_doc()
            entry = doc["repos"].get(repo)
            entry = dict(entry) if isinstance(entry, dict) else {}
            entry["shown"] = shown
            doc["repos"][repo] = entry
            atomic_write_json(self.home / "view.json", doc)
        return {"ok": True, "view": doc}


class _Handler(BaseHTTPRequestHandler):
    """Thin adapter: read the request, call TowerApp.handle, write the response."""

    server: "TowerServer"
    protocol_version = "HTTP/1.1"

    def _dispatch(self) -> None:
        body = b""
        length_raw = self.headers.get("Content-Length")
        if length_raw:
            try:
                length = int(length_raw)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._send(_error(400, "bad Content-Length"))
                return
            body = self.rfile.read(length)
        headers = {k: v for k, v in self.headers.items()}
        self._send(self.server.app.handle(self.command, self.path, headers, body))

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


class TowerServer(ThreadingHTTPServer):
    daemon_threads = True
    app: TowerApp


def make_server(port: int = 0, dist_dir: PathArg = None, home: PathArg = None) -> TowerServer:
    """Bind 127.0.0.1:``port`` (0 = any free port) and return the server, not yet serving.

    When ``home`` is given it is exported as TOWER_HOME so every Tower module agrees on it.
    """
    if home is not None:
        os.environ["TOWER_HOME"] = str(home)
    srv = TowerServer(("127.0.0.1", int(port)), _Handler)
    try:
        srv.app = TowerApp(int(srv.server_address[1]), dist_dir=dist_dir, home=home)
    except BaseException:
        srv.server_close()
        raise
    return srv
