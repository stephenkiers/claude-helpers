"""Tower command line: ``up``, ``add``, ``status``, ``timings``, ``token``.

``main`` returns the exit code and never raises for a user-facing failure. Every failure is exactly one
stderr line. ``up`` is a dry run (no flow3 command is ever run) unless ``--live`` is given. ``-h``/``--help``
prints usage to stdout and exits 0.
"""
from __future__ import annotations

import argparse
import contextlib
import logging
import threading
import time
from pathlib import Path
from typing import IO, Any, Callable, Optional, Sequence

from . import commands, tickets, timings
from .flow3cli import Gateway
from .orchestrator import Orchestrator
from .paths import repo_dir, tower_home
from .supervisor import Supervisor
from .server import ensure_token, make_server as _default_make_server
from .store import LockBusy, read_json
from .util import exc_line, one_line

log = logging.getLogger("tower")

DEFAULT_PORT = 8787


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # noqa: D401 - argparse hook
        raise _UsageError(message)


def _build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="tower", description="Tower: a local control surface over flow3 orchestrators.")
    sub = p.add_subparsers(dest="cmd", parser_class=_Parser, metavar="{up,add,status,timings,token}")
    up = sub.add_parser("up", help="serve the web UI and run one orchestrator per repo (dry run unless --live)")
    up.add_argument("--port", type=int, default=DEFAULT_PORT, help="port on 127.0.0.1 (default %(default)s)")
    up.add_argument("--live", action="store_true", help="really run flow3 commands")
    up.add_argument("--repo", action="append", default=[], help="repo name (repeat; pairs with --repo-root)")
    up.add_argument("--repo-root", action="append", default=[], help="repo checkout path (repeat)")
    up.add_argument("--max-ticks", type=int, default=None, help="stop after this many ticks (testing)")
    up.add_argument("--poll-secs", type=float, default=5.0, help="seconds between ticks")
    add = sub.add_parser("add", help="queue an issue for a repo (picked up by its orchestrator)")
    add.add_argument("issue", type=int)
    add.add_argument("--repo", default=None, help="repo name (required)")
    add.add_argument("--priority", default=None, help="urgent, high, normal or low")
    add.add_argument("--after", default=None, help="comma-separated issue numbers this one waits for")
    add.add_argument("--epic", default=None)
    add.add_argument("--title", default=None)
    sub.add_parser("status", help="list each repo's pending commands and tickets")
    sub.add_parser("timings", help="print the recent median and max duration per repo")
    sub.add_parser("token", help="print the API token")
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
    serve_started = False
    try:
        gateway = factory(dry_run)
        orchs = [Orchestrator(name, root, gateway, {}) for name, root in pairs]
        acquired: list[Orchestrator] = []
        try:
            for o in orchs:
                try:
                    o.acquire()
                except LockBusy as exc:
                    raise _UsageError(str(exc) or "orchestrator lock held for repo %s" % o.repo) from None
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

        stops = {o.repo: threading.Event() for o in orchs}

        def work(o: Orchestrator) -> None:
            try:
                o.run_forever(args.poll_secs, args.max_ticks, stops[o.repo])
            except BaseException as exc:  # keep one repo's failure from killing the others
                errors.append("%s: %s" % (o.repo, one_line(exc)))

        threads = [threading.Thread(target=work, args=(o,), daemon=True) for o in orchs]
        supervisor = Supervisor(gateway, args.poll_secs, errors.append)
        for o, t in zip(orchs, threads):
            supervisor.register(o, t, stops[o.repo])
        try:
            server.app.supervisor = supervisor
        except (AttributeError, TypeError):
            pass
        serving = threading.Thread(target=server.serve_forever, daemon=True)
        serving.start()
        serve_started = True
        for t in threads:
            t.start()
        if args.max_ticks is None:  # a bounded test run never raises a desktop notification
            threading.Thread(target=_alert_loop, args=(server.app, args.poll_secs), daemon=True).start()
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
        # F3: a repo's orchestrator thread that died is reported, not swallowed.
        for line in errors:
            out.write("orchestrator stopped: %s\n" % line)
        return 1 if errors else 0
    finally:
        try:
            # shutdown() blocks forever unless serve_forever() was started.
            if serve_started:
                server.shutdown()
        finally:
            server.server_close()


_ALERT_SUSTAINED_FAILURES = 3


def _alert_loop(app: Any, poll_secs: float) -> None:
    """Announce each new stop through a macOS notification; never raises.

    A failing pass is logged once per distinct message (so a repeating failure does not spam the log),
    and once more when it has failed several passes in a row, so a dead alerter is visible.
    """
    from .stop_alert import StopAlerter
    alerter = StopAlerter()
    seen: set[str] = set()
    failures = 0
    while True:
        try:
            alerter.poll((app.snapshot().get("needs") or {}).get("entries") or [])
            failures = 0
        except Exception as exc:  # noqa: BLE001 - the alert loop must outlive any one bad snapshot
            failures += 1
            message = exc_line(exc)
            if message not in seen:
                seen.add(message)
                log.warning("tower: stop alert poll failed: %s", message)
            if failures == _ALERT_SUSTAINED_FAILURES:
                log.warning("tower: stop alert poll has failed %d passes in a row; stop alerts may be off",
                            failures)
        time.sleep(max(5.0, float(poll_secs)))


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
    # No TTL: a CLI add is meant to wait until the repo's orchestrator next runs.
    out.write("%s\n" % commands.submit(args.repo, "add", payload, ttl_secs=None))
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


def _cmd_timings(out: IO[str]) -> int:
    home = tower_home()
    try:
        names = sorted(p.name for p in home.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        names = []
    rows: list[tuple[str, str, int, float, float]] = []
    for name in names:
        try:
            recent = timings.read_recent(name)
        except (OSError, ValueError):
            continue
        for kind in timings.GROUPS:
            summary = timings.summarise(recent.get(kind, []))
            if summary is None:
                continue
            rows.append((name, kind, summary["n"], summary["median_ms"], summary["max_ms"]))
    out.write("recent = last %d records per repo and kind\n" % timings.RECENT)
    if not rows:
        out.write("no timings recorded yet\n")
        return 0
    width = max(len(r[0]) for r in rows)
    kwidth = max(len(r[1]) for r in rows)
    out.write("%s  %s  %s  %s  %s\n" % ("repo".ljust(width), "kind".ljust(kwidth), "n", "median_ms", "max_ms"))
    for repo, kind, n, median, mx in rows:
        out.write("%s  %s  %s  %s  %s\n" % (repo.ljust(width), kind.ljust(kwidth), str(n).rjust(3),
                                             ("%.1f" % median).rjust(9), ("%.1f" % mx).rjust(6)))
    return 0


def main(argv: Optional[Sequence[str]] = None, *, make_server: Optional[Callable[..., Any]] = None,
         gateway_factory: Optional[Callable[[bool], Any]] = None, stdout: Optional[IO[str]] = None,
         stderr: Optional[IO[str]] = None) -> int:
    import sys

    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    try:
        try:
            with contextlib.redirect_stdout(out):
                args = _build_parser().parse_args(list(argv) if argv is not None else sys.argv[1:])
        except SystemExit as exc:  # only --help exits here; usage errors raise _UsageError
            if not exc.code:
                return 0
            raise
        if args.cmd is None:
            raise _UsageError("usage: tower up|add|status|timings|token")
        if args.cmd == "up":
            return _cmd_up(args, out, make_server, gateway_factory)
        if args.cmd == "add":
            return _cmd_add(args, out)
        if args.cmd == "status":
            return _cmd_status(out)
        if args.cmd == "timings":
            return _cmd_timings(out)
        out.write("%s\n" % ensure_token(Path(tower_home())))
        return 0
    except (_UsageError, ValueError, OSError) as exc:
        err.write("tower: %s\n" % one_line(exc))
        return 1
    except SystemExit as exc:
        err.write("tower: %s\n" % one_line(exc.code if exc.code else "exit"))
        return 1
