"""Tower command line: ``up``, ``add``, ``status``, ``token``.

``main`` returns the exit code and never raises for a user-facing failure. Every failure is exactly one
stderr line. ``up`` is a dry run (no flow3 command is ever run) unless ``--live`` is given.
"""
from __future__ import annotations

import argparse
import threading
from pathlib import Path
from typing import IO, Any, Callable, Optional, Sequence

from . import commands, tickets
from .flow3cli import Gateway
from .orchestrator import Orchestrator
from .paths import repo_dir, tower_home
from .server import ensure_token, make_server as _default_make_server
from .store import read_json

DEFAULT_PORT = 8787


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # noqa: D401 - argparse hook
        raise _UsageError(message)


def _one_line(text: object) -> str:
    return " ".join(str(text).split())


def _build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="tower", add_help=False)
    sub = p.add_subparsers(dest="cmd", parser_class=_Parser)
    up = sub.add_parser("up", add_help=False)
    up.add_argument("--port", type=int, default=DEFAULT_PORT)
    up.add_argument("--live", action="store_true")
    up.add_argument("--repo", action="append", default=[])
    up.add_argument("--repo-root", action="append", default=[])
    up.add_argument("--max-ticks", type=int, default=None)
    up.add_argument("--poll-secs", type=float, default=5.0)
    add = sub.add_parser("add", add_help=False)
    add.add_argument("issue", type=int)
    add.add_argument("--repo", default=None)
    add.add_argument("--priority", default=None)
    add.add_argument("--after", default=None)
    add.add_argument("--epic", default=None)
    add.add_argument("--title", default=None)
    sub.add_parser("status", add_help=False)
    sub.add_parser("token", add_help=False)
    return p


def _remembered_repos() -> list[tuple[str, str]]:
    home = tower_home()
    out: list[tuple[str, str]] = []
    try:
        names = sorted(p.name for p in home.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return out
    for name in names:
        try:
            repo_dir(name)
            ctl = read_json(home / name / "control.json", {})
        except (OSError, ValueError):
            continue
        root = ctl.get("repo_root") if isinstance(ctl, dict) else None
        if isinstance(root, str) and root:
            out.append((name, root))
    return out


def _cmd_up(args: argparse.Namespace, out: IO[str], make_server: Optional[Callable[..., Any]],
            gateway_factory: Optional[Callable[[bool], Any]]) -> int:
    if len(args.repo) != len(args.repo_root):
        raise _UsageError("each --repo needs a matching --repo-root (%d vs %d)" % (len(args.repo), len(args.repo_root)))
    pairs = list(zip(args.repo, args.repo_root)) if args.repo else _remembered_repos()
    for name, _root in pairs:
        repo_dir(name)  # ValueError on a bad name
    dry_run = not args.live
    factory = gateway_factory if gateway_factory is not None else (lambda d: Gateway(dry_run=d))
    maker = make_server if make_server is not None else _default_make_server
    try:
        server = maker(args.port)
    except OSError as exc:
        raise _UsageError("cannot listen on port %d: %s" % (args.port, exc)) from None
    try:
        gateway = factory(dry_run)
        orchs = [Orchestrator(name, root, gateway, {}) for name, root in pairs]
        acquired: list[Orchestrator] = []
        try:
            for o in orchs:
                try:
                    o.acquire()
                except SystemExit as exc:
                    raise _UsageError(str(exc.code) if exc.code else "tower: orchestrator lock held for repo %s" % o.repo) from None
                acquired.append(o)
        except _UsageError:
            for o in acquired:
                o.release()
            raise
        try:
            server.app.dry_run = dry_run
        except (AttributeError, TypeError):
            pass
        errors: list[str] = []

        def work(o: Orchestrator) -> None:
            try:
                o.run_forever(args.poll_secs, args.max_ticks)
            except BaseException as exc:  # keep one repo's failure from killing the others
                errors.append("%s: %s" % (o.repo, _one_line(exc)))

        threads = [threading.Thread(target=work, args=(o,), daemon=True) for o in orchs]
        serving = threading.Thread(target=server.serve_forever, daemon=True)
        serving.start()
        for t in threads:
            t.start()
        port = server.server_address[1]
        out.write("Tower: http://127.0.0.1:%d/#%s\n" % (port, server.app.token))
        if dry_run:
            out.write("DRY RUN: no flow3 command will be run (pass --live to launch flows)\n")
        out.flush()
        try:
            if args.max_ticks is not None:
                for t in threads:
                    t.join()
            else:
                serving.join()
        except KeyboardInterrupt:
            pass
        finally:
            for o in orchs:
                o.release()
        return 0
    finally:
        try:
            server.shutdown()
        finally:
            server.server_close()


def _cmd_add(args: argparse.Namespace, out: IO[str]) -> int:
    if not args.repo:
        raise _UsageError("add needs --repo")
    payload: dict[str, Any] = {"issue": args.issue, "title": args.title or "Issue %d" % args.issue}
    if args.priority is not None:
        payload["priority"] = args.priority
    deps: list[int] = []
    if args.after:
        try:
            deps = [int(x) for x in args.after.split(",")]
        except ValueError:
            raise _UsageError("--after must be comma-separated issue numbers") from None
    payload["depends_on"] = deps
    if args.epic is not None:
        payload["epic"] = args.epic
    out.write("%s\n" % commands.submit(args.repo, "add", payload))
    return 0


def _cmd_status(out: IO[str]) -> int:
    home = tower_home()
    try:
        names = sorted(p.name for p in home.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        names = []
    for name in names:
        try:
            rows = tickets.load(name)
            pend = len(commands.pending(name))
        except (OSError, ValueError):
            continue
        out.write("%s: %d pending command(s)\n" % (name, pend))
        for t in rows:
            out.write("  #%s %s\n" % (t.get("issue"), t.get("state")))
    return 0


def main(argv: Optional[Sequence[str]] = None, *, make_server: Optional[Callable[..., Any]] = None,
         gateway_factory: Optional[Callable[[bool], Any]] = None, stdout: Optional[IO[str]] = None,
         stderr: Optional[IO[str]] = None) -> int:
    import sys

    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    try:
        args = _build_parser().parse_args(list(argv) if argv is not None else sys.argv[1:])
        if args.cmd is None:
            raise _UsageError("usage: tower up|add|status|token")
        if args.cmd == "up":
            return _cmd_up(args, out, make_server, gateway_factory)
        if args.cmd == "add":
            return _cmd_add(args, out)
        if args.cmd == "status":
            return _cmd_status(out)
        out.write("%s\n" % ensure_token(Path(tower_home())))
        return 0
    except (_UsageError, ValueError, OSError) as exc:
        err.write("tower: %s\n" % _one_line(exc))
        return 1
    except SystemExit as exc:
        err.write("tower: %s\n" % _one_line(exc.code if exc.code else "exit"))
        return 1
