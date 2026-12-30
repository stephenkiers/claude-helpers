"""Tower command line: ``up``, ``add``, ``status``, ``timings``, ``token``, ``feedback``.

``main`` returns the exit code and never raises for a user-facing failure. Every failure is exactly one
stderr line. ``up`` is a dry run (no flow3 command is ever run) unless ``--live`` is given. ``-h``/``--help``
prints usage to stdout and exits 0.
"""
from __future__ import annotations

import argparse
import contextlib
import logging
import re
import threading
import time
from pathlib import Path
from typing import IO, Any, Callable, Optional, Sequence

from . import addplan, commands, feedback, tickets, timings
from .flow3cli import Gateway
from .orchestrator import Orchestrator, control_problem_line
from .paths import repo_dir, tower_home
from .supervisor import Supervisor
from .server import ensure_token, make_server as _default_make_server
from .store import LockBusy, UnreadableJson, read_json_strict
from .util import exc_line, one_line

log = logging.getLogger("tower")

DEFAULT_PORT = 8787

_CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f]')


def _strip_control_chars(text: str) -> str:
    """Remove control characters (including terminal escapes) from text."""
    return _CONTROL_CHARS.sub('', text)


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # noqa: D401 - argparse hook
        raise _UsageError(message)


def _build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="tower", description="Tower: a local control surface over flow3 orchestrators.")
    sub = p.add_subparsers(dest="cmd", parser_class=_Parser,
                           metavar="{up,add,requires,hold,release,status,timings,token,feedback}")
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
    add.add_argument("--priority", default=None,
                     help="a whole number 0-100 (or urgent/high/normal/low); default 30 for a new ticket")
    add.add_argument("--requires", default=None,
                     help="comma-separated issue numbers this one waits for (each one's work must be merged)")
    add.add_argument("--related", default=None,
                     help="comma-separated related issue numbers (a hint only; never affects order)")
    add.add_argument("--epic", action="store_true",
                     help="add the issue as an epic: it requires its sub-issues and never runs a flow")
    add.add_argument("--title", default=None)
    add.add_argument("--yes", action="store_true",
                     help="queue the open requirements and apply the GitHub links without asking")
    rq = sub.add_parser("requires", help="replace a queued ticket's requirements")
    rq.add_argument("issue", type=int)
    rq.add_argument("--repo", default=None, help="repo name (required)")
    rq.add_argument("--on", default=None, help="comma-separated issue numbers this one waits for")
    rq.add_argument("--none", action="store_true", help="clear its requirements")
    for verb, text in (("hold", "queue a hold: flows in scope park at their next stage boundary"),
                       ("release", "queue the release of a hold")):
        cmd = sub.add_parser(verb, help=text)
        cmd.add_argument("issue", type=int, nargs="?", help="a ticket's issue number")
        cmd.add_argument("--epic", type=int, default=None, help="every ticket in this epic's group")
        cmd.add_argument("--whole-repo", dest="whole_repo", action="store_true",
                         help="every ticket in the repo")
        cmd.add_argument("--repo", default=None, help="repo name (required)")
        if verb == "hold":
            cmd.add_argument("--reason", default=None, help="why (shown on the hold)")
    sub.add_parser("status", help="list each repo's pending commands and tickets")
    sub.add_parser("timings", help="print the recent median and max duration per repo")
    sub.add_parser("token", help="print the API token")
    sub.add_parser("feedback", help="list the \"This card isn't helping\" notes kept on this machine")
    return p


def _remembered_repos() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return ``(pairs, skipped)``: the (name, root) pairs remembered in each repo's control.json, and
    (name, message) for each validly named repo whose control.json is bad. A missing control.json, or a
    valid one without a repo_root, is skipped silently. A skipped repo is not started, and nothing is
    written to its control.json; the other repos start as usual."""
    home = tower_home()
    out: list[tuple[str, str]] = []
    skipped: list[tuple[str, str]] = []
    try:
        names = sorted(p.name for p in home.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return out, skipped
    for name in names:
        try:
            repo_dir(name)
        except (OSError, ValueError):
            continue
        try:
            ctl = read_json_strict(home / name / "control.json", {}, dict)
        except UnreadableJson as exc:
            skipped.append((name, control_problem_line(exc)))
            continue
        root = ctl.get("repo_root")
        if isinstance(root, str) and root:
            out.append((name, root))
    return out, skipped


def _cmd_up(args: argparse.Namespace, out: IO[str], make_server: Optional[Callable[..., Any]],
            gateway_factory: Optional[Callable[[bool], Any]]) -> int:
    if len(args.repo) != len(args.repo_root):
        raise _UsageError("each --repo needs a matching --repo-root (%d vs %d)" % (len(args.repo), len(args.repo_root)))
    skipped: list[tuple[str, str]]
    if args.repo:
        pairs, skipped = list(zip(args.repo, args.repo_root)), []
    else:
        pairs, skipped = _remembered_repos()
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
        for name, message in skipped:
            out.write("not started: %s: %s\n" % (name, message))
            log.warning("tower: not started: %s: %s", name, message)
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


def _hidden_by_default(snap: Any) -> set[str]:
    """Repos the stored view (``view.json``) hides: ``shown`` is exactly False. Tolerates a malformed view."""
    view = snap.get("view")
    repos = view.get("repos") if isinstance(view, dict) else None
    if not isinstance(repos, dict):
        return set()
    return {repo for repo, entry in repos.items() if isinstance(entry, dict) and entry.get("shown") is False}


def _alert_loop(app: Any, poll_secs: float) -> None:
    """Announce each new needs-you item through a macOS notification; never raises.

    The snapshot carries every repo's entries; alerts follow the stored view, not any browser window's.
    A failing pass is logged once per distinct message (so a repeating failure does not spam the log),
    and once more when it has failed several passes in a row, so a dead alerter is visible.
    """
    from .stop_alert import StopAlerter
    alerter = StopAlerter()
    seen: set[str] = set()
    failures = 0
    while True:
        try:
            snap = app.snapshot()
            unreadable = [(repo, row.get("name")) for repo, rows in (snap.get("flows") or {}).items()
                          for row in rows if row.get("status") == "unreadable"]
            hidden = _hidden_by_default(snap)
            entries = [e for e in (snap.get("needs") or {}).get("entries") or [] if e.get("repo") not in hidden]
            alerter.poll(entries, snap.get("repo_errors") or (), unreadable)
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


def _issue_list(raw: Optional[str], flag: str) -> list[int]:
    """Comma-separated issue numbers (``#`` and spaces allowed) as ints; [] for None or empty."""
    if not raw:
        return []
    try:
        nums = [int(x.strip().lstrip("#")) for x in raw.split(",") if x.strip()]
    except ValueError:
        raise _UsageError("%s must be comma-separated issue numbers" % flag) from None
    # Issue numbers must be between 1 and 2^31-1 (2147483647)
    if any(n < 1 or n > 2147483647 for n in nums):
        raise _UsageError("%s must be issue numbers from 1 to 2147483647" % flag)
    return nums


def _cmd_add(args: argparse.Namespace, out: IO[str]) -> int:
    if not args.repo:
        raise _UsageError("add needs --repo")
    payload: dict[str, Any] = {"issue": args.issue, "title": args.title or "Issue %d" % args.issue}
    if args.priority is not None:
        try:
            payload["priority"] = tickets.parse_priority(args.priority)
        except ValueError as exc:
            raise _UsageError(str(exc)) from None
    payload["requires"] = _issue_list(args.requires, "--requires")
    payload["related"] = _issue_list(args.related, "--related")
    commands.validate("add", payload)  # refuse bad input before asking the provider anything
    payloads = _planned(args, payload, out)
    for p in payloads:  # all or nothing: refuse before the first one is queued
        commands.validate("add", p)
    # No TTL: a CLI add is meant to wait until the repo's orchestrator next runs.
    for p in payloads:
        out.write("%s\n" % commands.submit(args.repo, "add", p, ttl_secs=None))
    return 0


def _issues_text(nums: list[int]) -> str:
    return "(none)" if not nums else ", ".join("#%d" % n for n in nums)


def _cmd_requires(args: argparse.Namespace, out: IO[str]) -> int:
    """Queue a replacement of a queued ticket's requirements, after checking it could be queued."""
    if not args.repo:
        raise _UsageError("requires needs --repo")
    if sum([args.on is not None, bool(args.none)]) != 1:
        raise _UsageError("give exactly one of --on A,B or --none")
    if args.none:
        new: list[int] = []
    else:
        new = list(dict.fromkeys(_issue_list(args.on, "--on")))
        if not new:
            raise _UsageError("--on needs at least one issue number; use --none to clear")
    payload: dict[str, Any] = {"issue": args.issue, "requires": new}
    commands.validate("set_requires", payload)  # refuse bad input before anything is queued
    old = addplan.check_requires(args.repo, args.issue, new)
    provider = addplan.provider_for(args.repo)
    if provider is None:
        if new:
            out.write("warning: no issue provider for %s; issue numbers were not checked\n" % args.repo)
    else:
        for n in new:
            if n in old:
                continue
            try:
                found = provider.get_issue(n)
            except Exception as exc:  # not-found and gh failures both refuse: nothing is queued
                raise ValueError("#%d could not be looked up: %s; nothing was queued "
                                 "(retry when the provider is reachable)" % (n, one_line(exc))) from None
            if found is None:
                raise ValueError("#%d could not be looked up: not found; nothing was queued "
                                 "(retry when the provider is reachable)" % n)
    out.write("#%d requires: %s -> %s\n" % (args.issue, _issues_text(old), _issues_text(new)))
    out.write("queued; applied at the next orchestrator tick, which can still refuse it "
              "(for example if the ticket launches first)\n")
    out.write("%s\n" % commands.submit(args.repo, "set_requires", payload, ttl_secs=None))
    return 0


def _cmd_hold_release(args: argparse.Namespace, kind: str, out: IO[str]) -> int:
    """Queue a hold or release for one scope (a ticket, an epic group or the whole repo)."""
    if not args.repo:
        raise _UsageError("%s needs --repo" % kind)
    chosen = [args.issue is not None, args.epic is not None, bool(args.whole_repo)]
    if sum(chosen) != 1:
        raise _UsageError("give exactly one of ISSUE, --epic N or --whole-repo")
    if args.issue is not None:
        payload: dict[str, Any] = {"scope": "ticket", "target": args.issue}
    elif args.epic is not None:
        payload = {"scope": "epic", "target": args.epic}
    else:
        payload = {"scope": "repo"}
    if kind == "hold" and args.reason is not None:
        payload["reason"] = args.reason
    commands.validate(kind, payload)  # refuse bad input before anything is queued
    # A hold has no TTL, as for add: it waits until the repo's orchestrator next runs. A release
    # expires: it lifts by scope and target, so a stale one could lift a hold placed after it.
    ttl = None if kind == "hold" else commands.DEFAULT_TTL_SECS
    out.write("%s\n" % commands.submit(args.repo, kind, payload, ttl_secs=ttl))
    return 0


def _planned(args: argparse.Namespace, payload: dict[str, Any], out: IO[str]) -> list[dict[str, Any]]:
    """The add payloads to queue: ``payload`` alone without a provider, else what the add plan and the
    user's one answer give."""
    provider = addplan.provider_for(args.repo)
    if provider is None:
        if not args.epic:
            out.write("warning: no issue provider for %s; requirements in the issue body were not read\n"
                      % args.repo)
            return [payload]
        if not payload["requires"]:
            raise ValueError("--epic needs an issue provider to find sub-issues, or --requires")
        return [dict(payload, kind="epic")]
    plan = addplan.build(args.repo, args.issue, provider, title=args.title,
                         priority=payload.get("priority"),
                         requires=payload["requires"], related=payload["related"], epic=args.epic)
    for warning in plan["warnings"]:
        out.write("warning: %s\n" % one_line(warning))
    if plan.get("incomplete") and args.yes:
        raise ValueError("cannot queue with --yes: some requirements could not be looked up")
    if args.epic:
        _show_epic(plan, args.repo, out)
        return plan["accept"] if args.yes or _confirmed("Queue the epic and everything listed?",
                                                        "Queuing the epic and everything listed.",
                                                        "Not queuing anything.", out) else []
    offered = {o["issue"]: o["title"] for o in plan["offers"]}
    shown = [link for link in plan["links"] if link["source"] != "given" or link["issue"] in offered]
    accepted = True
    if shown:
        out.write("Requirements found for #%d:\n" % args.issue)
        for link in shown:
            n = link["issue"]
            what = _strip_control_chars(one_line(offered[n])) if n in offered else (
                "already queued" if link["queued"] else "%s, not queued" % link["state"])
            if link.get("flow"):
                what += ", flow running at %s" % link["flow"]
            out.write("  #%d %s (required by #%d, %s)\n" % (n, what, link["from"], link["source"]))
        if not args.yes:
            accepted = _confirmed("Apply these links and queue the open ones?",
                                 "Applying links and queuing the open ones.",
                                 "Not queuing anything.", out)
    elif plan.get("incomplete"):
        out.write("Could not look up all requirements for #%d.\n" % args.issue)
        if not args.yes:
            accepted = _confirmed("Continue and queue only what was found?",
                                 "Queuing what was found.",
                                 "Not queuing anything.", out)
    return plan["accept" if accepted else "decline"]


def _confirmed(question: str, yes_outcome: str, no_outcome: str, out: IO[str]) -> bool:
    """Ask a yes/no question and return True if user answers yes. Explain outcomes."""
    out.write("%s [y/N] " % question)
    out.flush()
    try:
        answer = input().strip().lower()
        result = answer in ("y", "yes")
        if result:
            out.write("%s\n" % yes_outcome)
        else:
            out.write("%s\n" % no_outcome)
        return result
    except EOFError:
        out.write("%s\n" % no_outcome)
        return False


def _show_epic(plan: dict[str, Any], repo: str, out: IO[str]) -> None:
    """The whole epic plan: each requirement of the epic, then the links between the others."""
    root = plan["issue"]

    def describe(link: dict[str, Any]) -> str:
        text = "#%d %s (%s)" % (link["issue"], _strip_control_chars(one_line(link["title"])), link["source"])
        if link["state"] == "closed":
            return text + " - closed (met only if its work is merged)"
        if link.get("flow"):
            return text + " - flow running at %s, adopted" % link["flow"]
        return text + (" - already queued" if link["queued"] else "")

    out.write("Epic #%d %s\n" % (root, _strip_control_chars(one_line(plan["title"]))))
    direct = [link for link in plan["links"] if link["from"] == root]
    for link in direct:
        out.write("  %s\n" % describe(link))
    if not direct:
        out.write("  no requirements found\n")
    between = [link for link in plan["links"] if link["from"] != root]
    if between:
        out.write("Links between them:\n")
        for link in between:
            out.write("  #%d requires %s\n" % (link["from"], describe(link)))
    hints = plan.get("hints") or []
    if hints:
        out.write("Possible links not read (lines starting Needs, After or Wait):\n")
        for hint in hints:
            n = hint["issue"]
            mentions = ", ".join("#%d" % m for m in hint["mentions"])
            lines = " | ".join(_strip_control_chars(one_line(line)) for line in hint["lines"])
            out.write("  #%d mentions %s: %s\n" % (n, mentions, lines))
            if hint["launched"]:
                out.write("    #%d has already launched; hold it with: python3 -m scripts.tower hold %d --repo %s\n"
                          % (n, n, repo))
            else:
                on = list(dict.fromkeys([*hint["requires"], *hint["mentions"]]))
                out.write("    to make #%d wait for them: python3 -m scripts.tower requires %d --repo %s --on %s\n"
                          % (n, n, repo, ",".join(str(m) for m in on)))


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
    unreadable: list[str] = []
    for name in names:
        try:
            recent, err = timings.read_recent_checked(name)
        except ValueError:
            continue
        if err is not None:
            unreadable.append("%s: timings log unreadable (%s)\n" % (name, err))
            continue
        for kind in timings.GROUPS:
            summary = timings.summarise(recent.get(kind, []))
            if summary is None:
                continue
            rows.append((name, kind, summary["n"], summary["median_ms"], summary["max_ms"]))
    out.write("recent = last %d records per repo and kind\n" % timings.RECENT)
    for line in unreadable:
        out.write(line)
    if not rows:
        if not unreadable:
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
            raise _UsageError("usage: tower up|add|requires|hold|release|status|timings|token|feedback")
        if args.cmd == "up":
            return _cmd_up(args, out, make_server, gateway_factory)
        if args.cmd == "add":
            return _cmd_add(args, out)
        if args.cmd == "requires":
            return _cmd_requires(args, out)
        if args.cmd in ("hold", "release"):
            return _cmd_hold_release(args, args.cmd, out)
        if args.cmd == "status":
            return _cmd_status(out)
        if args.cmd == "timings":
            return _cmd_timings(out)
        if args.cmd == "feedback":
            return feedback.write_list(out)
        out.write("%s\n" % ensure_token(Path(tower_home())))
        return 0
    except (_UsageError, ValueError, OSError) as exc:
        err.write("tower: %s\n" % one_line(exc))
        return 1
    except SystemExit as exc:
        err.write("tower: %s\n" % one_line(exc.code if exc.code else "exit"))
        return 1
