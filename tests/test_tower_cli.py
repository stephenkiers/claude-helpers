#!/usr/bin/env python3
"""
Tower T17: scripts/tower/cli.py and scripts/tower/__main__.py (`python3 -m scripts.tower up|add|status|token`).

No socket is bound (this sandbox refuses bind), no flow3 command is run, no model is called. The CLI is driven
through injection points; the one test that needs a real socket probes bind first and prints SKIP on EPERM.

Assumed interface (the scope leaves these open; the implementation must conform to this file):

  main(argv: list[str] | None = None, *, make_server=None, gateway_factory=None,
       stdout=None, stderr=None) -> int
      argv excludes the program name (["up", "--port", "9000"]). Returns the exit code and never raises for a
      user-facing failure and never calls sys.exit itself (the __main__ module does `sys.exit(main())`).
      stdout / stderr default to sys.stdout / sys.stderr (file-like objects with .write).
      Exit 0 on success. Exit 1 on any failure (bad arguments, unknown or missing subcommand, refused command,
      port in use, orchestrator lock held, ...) with EXACTLY ONE line on stderr (one trailing newline) and
      nothing queued or started; no usage dump, no traceback.

  make_server(port: int, dist_dir=None, home=None) -> server     (default: scripts.tower.server.make_server)
      Must be called with the requested port (positional or `port=`), once, by `up`. The returned object is used
      only through: .server_address (host, port) (the BOUND port is the one printed), .app.token, .serve_forever(),
      .shutdown(), .server_close(). `up` runs serve_forever in a background thread and calls shutdown() then
      server_close() before returning. If make_server raises OSError, `up` returns 1 with one stderr line that
      names the port; it must not have started any orchestrator.

  gateway_factory(dry_run: bool) -> gateway                       (default: Gateway(dry_run=dry_run))
      Called by `up`; dry_run is True unless --live was given. The one gateway is shared by every repo's orchestrator.
      Without --live no flow3 command may be run, whatever the factory (or default) builds.

  up [--port N (default 8787)] [--live] [--repo R --repo-root PATH]... [--max-ticks N] [--poll-secs S]
      Each --repo pairs with the --repo-root at the same position; a count mismatch is exit 1.
      With no --repo, up serves every repo whose <TOWER_HOME>/<repo>/control.json has a "repo_root" (remembered).
      For each repo it records repo_root in <repo>/control.json (the orchestrator does this on its first tick),
      then runs one scripts.tower.orchestrator.Orchestrator(repo, repo_root, gateway, cfg) on its own thread,
      calling run_forever(poll_secs, max_ticks). The repo_root is passed to the gateway unchanged, so a repo's
      flows are only ever launched with that repo's own root.
      --max-ticks N and --poll-secs S are hidden test options (poll default 5): with --max-ticks the orchestrators
      stop after N ticks, then `up` shuts the server down and returns 0. Without it `up` runs until interrupted.
      On success stdout has the URL as `http://127.0.0.1:<bound port>/#<token>` (token = <TOWER_HOME>/token content),
      and, without --live, a line containing "DRY RUN" (with --live no line contains it).
      If another orchestrator already holds a repo's lock, up returns 1 with one line naming the repo.

  add ISSUE --repo R [--priority P] [--requires N,N,...] [--related N,N,...] [--epic] [--title T]
      Queues ONE command via scripts.tower.commands.submit(R, "add", payload) with payload
      {"issue": int, "title": str (non-empty; defaults if --title is absent), ["priority": P], "requires": [ints], "related": [ints],
       ["kind": "epic"]}. It never writes tickets.json. Prints the command id (one line) on stdout; exit 0.
      A bad priority, non-integer issue or --requires/--related item, or missing --repo is exit 1 with one line and no command.

  status
      Read-only. For every repo directory under TOWER_HOME prints at least the repo name, and for each ticket its
      issue number and state, and the number of pending commands. Exit 0 (also with no repos).

  token
      Prints the token (creating <TOWER_HOME>/token with mode 0600 on first use) as the only stdout line. Exit 0.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import errno
import io
import os
import re
import socket
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-cli-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import commands, tickets  # noqa: E402
from scripts.tower.flow3cli import Gateway  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402
from scripts.tower.paths import tower_home  # noqa: E402
from scripts.tower.store import read_json  # noqa: E402

h = Harness("Tower CLI")

try:
    from scripts.tower import cli  # noqa: E402
except Exception as exc:  # expected before the implementation exists
    h.test_result("scripts.tower.cli imports", False, repr(exc))
    h.summarize_and_exit()


class FakeServer:
    """Stands in for TowerServer: records its life cycle, never binds."""

    def __init__(self, port: int) -> None:
        self.server_address = ("127.0.0.1", port or 18787)
        from scripts.tower.server import ensure_token
        self.app = SimpleNamespace(token=ensure_token(tower_home()))
        self.served = threading.Event()
        self.stop = threading.Event()
        self.shut = False
        self.shut_before_serving = False
        self.closed = False

    def serve_forever(self) -> None:
        self.served.set()
        self.stop.wait(10)  # bounded so a CLI that forgets shutdown() cannot hang the suite

    def shutdown(self) -> None:
        # Like socketserver, shutdown() before serve_forever() ever ran would block forever.
        self.shut_before_serving = not self.served.is_set()
        self.shut = True
        self.stop.set()

    def server_close(self) -> None:
        self.closed = True


class ServerMaker:
    def __init__(self, error: Optional[BaseException] = None) -> None:
        self.error = error
        self.ports: List[int] = []
        self.servers: List[FakeServer] = []

    def __call__(self, port: int = 0, dist_dir: Any = None, home: Any = None) -> FakeServer:
        self.ports.append(port)
        if self.error is not None:
            raise self.error
        srv = FakeServer(port)
        self.servers.append(srv)
        return srv


class Recorder:
    """A flow3 runner that records every call (a real Gateway wraps it)."""

    def __init__(self) -> None:
        self.calls: List[List[str]] = []
        self.lock = threading.Lock()

    def __call__(self, argv: List[str], stdin_bytes: Any, env: Dict[str, str], timeout: float,
                 cwd: Optional[str]) -> Tuple[int, str, str]:
        with self.lock:
            self.calls.append(list(argv))
        return 0, "", ""


class GatewayMaker:
    def __init__(self, recorder: Recorder) -> None:
        self.recorder = recorder
        self.dry_runs: List[bool] = []

    def __call__(self, dry_run: bool) -> Gateway:
        self.dry_runs.append(dry_run)
        return Gateway(dry_run=dry_run, runner=self.recorder)


def run(argv: List[str], **kw: Any) -> Tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, stdout=out, stderr=err, **kw)
    return code, out.getvalue(), err.getvalue()


def one_line(err: str) -> bool:
    return err.endswith("\n") and err.count("\n") == 1 and bool(err.strip())


def up_args(*extra: str) -> List[str]:
    return ["up", "--max-ticks", "1", "--poll-secs", "0", *extra]


def scenario(name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception:
        h.test_result("%s ran without an unexpected exception" % name, False, traceback.format_exc())


def mkroot(name: str) -> str:
    p = TMP / "repos" / name
    p.mkdir(parents=True, exist_ok=True)
    return str(p)


# ---- acceptance 1: up without --live never runs a flow3 command -----------------------------------
def dry_run() -> None:
    root = mkroot("alpha")
    commands.submit("alpha", "add", {"issue": 1, "title": "One"})
    rec, gm, sm = Recorder(), None, ServerMaker()
    gm = GatewayMaker(rec)
    code, out, err = run(up_args("--repo", "alpha", "--repo-root", root), make_server=sm, gateway_factory=gm)
    h.test_result("up (no --live) exits 0", code == 0 and err == "", repr((code, err)))
    h.test_result("up without --live builds a dry-run gateway", gm.dry_runs == [True], repr(gm.dry_runs))
    h.test_result("up without --live never runs a flow3 command", rec.calls == [], repr(rec.calls))
    h.test_result("up without --live still consumed the queued command",
                  commands.pending("alpha") == [] and any(t["issue"] == 1 for t in tickets.load("alpha")))
    h.test_result("up without --live says DRY RUN", "DRY RUN" in out, out)

    # default gateway (no factory injected): patch subprocess.run and prove nothing is spawned
    spawned: List[Any] = []
    real = subprocess.run

    def spy(*a: Any, **k: Any) -> Any:
        spawned.append(a)
        raise AssertionError("a subprocess was started in dry run")

    subprocess.run = spy  # type: ignore[assignment]
    try:
        commands.submit("alpha", "add", {"issue": 2, "title": "Two"})
        code2, _, err2 = run(up_args("--repo", "alpha", "--repo-root", root), make_server=ServerMaker())
    finally:
        subprocess.run = real  # type: ignore[assignment]
    h.test_result("default gateway without --live starts no subprocess", spawned == [] and code2 == 0,
                  repr((spawned, code2, err2)))


def live_run() -> None:
    root = mkroot("beta")
    commands.submit("beta", "add", {"issue": 5, "title": "Five"})
    rec = Recorder()
    gm = GatewayMaker(rec)
    code, out, err = run(up_args("--live", "--repo", "beta", "--repo-root", root),
                         make_server=ServerMaker(), gateway_factory=gm)
    h.test_result("up --live exits 0 with a live gateway", code == 0 and gm.dry_runs == [False], repr((code, err, gm.dry_runs)))
    h.test_result("up --live does not print DRY RUN", "DRY RUN" not in out, out)
    runs = [c for c in rec.calls if "run" in c]
    h.test_result("up --live launches the queued ticket with the repo's own root",
                  len(runs) == 1 and root in runs[0] and "beta" in runs[0] and "5" in runs[0], repr(rec.calls))


# ---- scope: URL, token, remembered roots, several repos -------------------------------------------
def url_and_roots() -> None:
    root_a, root_b = mkroot("urla"), mkroot("urlb")
    sm = ServerMaker()
    rec = Recorder()
    code, out, err = run(up_args("--port", "9123", "--live", "--repo", "urla", "--repo-root", root_a,
                                 "--repo", "urlb", "--repo-root", root_b),
                         make_server=sm, gateway_factory=GatewayMaker(rec))
    token = (tower_home() / "token").read_text().strip()
    h.test_result("up passes the requested port to make_server", sm.ports == [9123], repr(sm.ports))
    h.test_result("up prints http://127.0.0.1:<port>/#<token>", "http://127.0.0.1:9123/#%s" % token in out, out)
    h.test_result("up serves, then shuts the server down and closes it",
                  bool(sm.servers) and sm.servers[0].served.is_set() and sm.servers[0].shut and sm.servers[0].closed)
    ca = read_json(tower_home() / "urla" / "control.json", {})
    cb = read_json(tower_home() / "urlb" / "control.json", {})
    h.test_result("repo roots are remembered in <repo>/control.json",
                  ca.get("repo_root") == root_a and cb.get("repo_root") == root_b, repr((ca, cb)))
    # remembered roots: up with no --repo serves them again
    commands.submit("urla", "add", {"issue": 7, "title": "Seven"})
    commands.submit("urlb", "add", {"issue": 8, "title": "Eight"})
    rec2 = Recorder()
    code2, _, err2 = run(up_args("--live"), make_server=ServerMaker(), gateway_factory=GatewayMaker(rec2))
    by_issue = {c[c.index("run") + 1]: c for c in rec2.calls if "run" in c}
    h.test_result("up with no --repo serves the remembered repos, each with its own root",
                  code2 == 0 and root_a in by_issue.get("7", []) and root_b in by_issue.get("8", [])
                  and root_b not in by_issue.get("7", []), repr((code2, err2, rec2.calls)))
    h.test_result("default port is 8787", _default_port() == 8787)


def _default_port() -> Optional[int]:
    sm = ServerMaker()
    run(up_args(), make_server=sm, gateway_factory=GatewayMaker(Recorder()))
    return sm.ports[0] if sm.ports else None


def bad_up_args() -> None:
    code, out, err = run(up_args("--repo", "alpha"), make_server=ServerMaker(), gateway_factory=GatewayMaker(Recorder()))
    h.test_result("up with --repo but no --repo-root exits 1 with one line", code == 1 and one_line(err), repr((code, err)))


# ---- acceptance 3: second up on the same port ------------------------------------------------------
def port_in_use() -> None:
    root = mkroot("gamma")
    sm = ServerMaker(OSError(errno.EADDRINUSE, "Address already in use"))
    rec = Recorder()
    code, out, err = run(up_args("--port", "8788", "--repo", "gamma", "--repo-root", root),
                         make_server=sm, gateway_factory=GatewayMaker(rec))
    h.test_result("a second up on the same port exits 1", code == 1, repr(code))
    h.test_result("a second up on the same port writes exactly one stderr line", one_line(err), repr(err))
    h.test_result("the one line names the port", "8788" in err, err)
    h.test_result("no traceback and no URL on a refused up", "Traceback" not in err and "http://" not in out, out + err)
    h.test_result("a refused up ran no flow3 command", rec.calls == [])


def lock_held() -> None:
    root = mkroot("delta")
    holder = Orchestrator("delta", root, Gateway(dry_run=True), {})
    holder.acquire()
    try:
        maker = ServerMaker()
        code, out, err = run(up_args("--repo", "delta", "--repo-root", root),
                             make_server=maker, gateway_factory=GatewayMaker(Recorder()))
    finally:
        holder.release()
    h.test_result("up exits 1 with one line naming the repo when its orchestrator lock is held",
                  code == 1 and one_line(err) and "delta" in err, repr((code, err)))
    srv = maker.servers[0]
    h.test_result("a refused lock never calls shutdown() on a server that was not serving (it would hang)",
                  not srv.shut and srv.closed, repr((srv.shut, srv.closed)))


# ---- acceptance 2: add writes a command, not tickets.json ------------------------------------------
def add_cmd() -> None:
    code, out, err = run(["add", "42", "--repo", "eps", "--priority", "high", "--requires", "3,4", "--related", "5",
                          "--title", "Do the thing"])
    pend = commands.pending("eps")
    h.test_result("add exits 0 with nothing on stderr", code == 0 and err == "", repr((code, err)))
    h.test_result("add writes exactly one command", len(pend) == 1, repr(pend))
    p = pend[0] if pend else {"kind": None, "payload": {}}
    h.test_result("add writes an 'add' command with the issue, title, priority and deps",
                  p["kind"] == "add" and p["payload"].get("issue") == 42
                  and p["payload"].get("title") == "Do the thing" and p["payload"].get("priority") == 65
                  and p["payload"].get("requires") == [3, 4] and p["payload"].get("related") == [5] and "epic" not in p["payload"], repr(p))
    h.test_result("add does not write tickets.json", not (tower_home() / "eps" / "tickets.json").exists())
    # With no issue provider, add also prints one warning line before the id (cli._planned).
    lines = out.splitlines()
    h.test_result("add prints the command id as its last line, after only the no-provider warning",
                  bool(pend) and bool(lines) and lines[-1] == pend[0]["id"]
                  and all(ln.startswith("warning: no issue provider") for ln in lines[:-1]) and len(lines) <= 2, out)
    # the queued command is valid for the orchestrator: a tick turns it into a ticket
    from datetime import datetime, timezone
    Orchestrator("eps", mkroot("eps"), Gateway(dry_run=True), {}).tick(datetime.now(timezone.utc))
    h.test_result("the orchestrator turns the queued add into a ticket",
                  [t["issue"] for t in tickets.load("eps")] == [42])
    # defaults
    code2, _, _ = run(["add", "43", "--repo", "eps"])
    h.test_result("add with only an issue and --repo queues a valid command",
                  code2 == 0 and any(c["payload"].get("issue") == 43 and c["payload"].get("title") for c in commands.pending("eps")))


def add_errors() -> None:
    cases = {
        "bad priority": ["add", "9", "--repo", "zeta", "--priority", "whenever"],
        "non-integer issue": ["add", "abc", "--repo", "zeta"],
        "bad --requires item": ["add", "9", "--repo", "zeta", "--requires", "1,x"],
        "bad --related item": ["add", "9", "--repo", "zeta", "--related", "x"],
        "removed --after flag": ["add", "9", "--repo", "zeta", "--after", "1"],
        "missing --repo": ["add", "9"],
    }
    for label, argv in cases.items():
        code, out, err = run(argv)
        h.test_result("add refuses %s: exit 1, one line" % label, code == 1 and one_line(err), repr((code, err)))
    h.test_result("refused adds queue nothing", commands.pending("zeta") == [])


# ---- status, token, dispatch ------------------------------------------------------------------------
def status_cmd() -> None:
    tickets.add("theta", 11, "Eleven", "urgent")
    tickets.add("theta", 12, "Twelve", "low")
    tickets.set_state("theta", 12, "launched")
    commands.submit("theta", "pause", {"paused": True})
    before = sorted(str(p.relative_to(tower_home())) for p in tower_home().rglob("*"))
    code, out, err = run(["status"])
    after = sorted(str(p.relative_to(tower_home())) for p in tower_home().rglob("*"))
    h.test_result("status exits 0", code == 0 and err == "", repr((code, err)))
    h.test_result("status shows the repo, each ticket's issue and state",
                  "theta" in out and "11" in out and "queued" in out and "12" in out and "launched" in out, out)
    h.test_result("status shows the pending command count", re.search(r"\b1\b", out) is not None, out)
    h.test_result("status is read-only", before == after)
    empty = TMP / "emptyhome"
    old = os.environ["TOWER_HOME"]
    os.environ["TOWER_HOME"] = str(empty)
    try:
        code2, _, err2 = run(["status"])
    finally:
        os.environ["TOWER_HOME"] = old
    h.test_result("status with no repos exits 0", code2 == 0 and err2 == "", repr((code2, err2)))


def token_cmd() -> None:
    code, out, err = run(["token"])
    path = tower_home() / "token"
    h.test_result("token exits 0 and prints one line", code == 0 and err == "" and out.count("\n") == 1, repr((code, out, err)))
    h.test_result("token prints the token file's content", path.is_file() and out.strip() == path.read_text().strip() != "")
    h.test_result("token file is mode 0600", (path.stat().st_mode & 0o777) == 0o600, oct(path.stat().st_mode))
    code2, out2, _ = run(["token"])
    h.test_result("token is stable across calls", code2 == 0 and out2 == out)


def dispatch_errors() -> None:
    for label, argv in (("no subcommand", []), ("unknown subcommand", ["bogus"]), ("unknown option", ["up", "--nope"]),
                        ("bad port", ["up", "--port", "abc"])):
        code, out, err = run(argv, make_server=ServerMaker(), gateway_factory=GatewayMaker(Recorder()))
        h.test_result("%s: exit 1 with one stderr line" % label, code == 1 and one_line(err), repr((code, err)))


def help_cmd() -> None:
    for argv in (["--help"], ["-h"], ["up", "--help"], ["add", "-h"]):
        code, out, err = run(argv, make_server=ServerMaker(), gateway_factory=GatewayMaker(Recorder()))
        h.test_result("%s prints usage to stdout and exits 0 (F43)" % " ".join(argv),
                      code == 0 and err == "" and "usage: tower" in out, repr((code, out[:120], err)))
    code, out, _ = run(["--help"])
    h.test_result("top-level help lists every subcommand", all(w in out for w in ("up", "add", "status", "token")), out)


def add_no_ttl() -> None:
    code, _, _ = run(["add", "77", "--repo", "ttlrepo"])
    pend = commands.pending("ttlrepo")
    h.test_result("add submits with no TTL so it waits for the orchestrator",
                  code == 0 and len(pend) == 1 and pend[0].get("ttl_secs") is None, repr(pend))


def thread_error_reported() -> None:
    root = mkroot("kappa")
    real = cli.Orchestrator.run_forever

    def boom(self: Any, *a: Any, **k: Any) -> None:
        raise RuntimeError("kappa\nexploded")

    cli.Orchestrator.run_forever = boom  # type: ignore[method-assign]
    try:
        code, out, err = run(up_args("--repo", "kappa", "--repo-root", root),
                             make_server=ServerMaker(), gateway_factory=GatewayMaker(Recorder()))
    finally:
        cli.Orchestrator.run_forever = real  # type: ignore[method-assign]
    h.test_result("a dead orchestrator thread is printed on one line and up exits 1 (F3)",
                  code == 1 and "orchestrator stopped: kappa: kappa exploded" in out, repr((code, out, err)))


def module_entry() -> None:
    env = dict(os.environ)
    p = subprocess.run([sys.executable, "-m", "scripts.tower", "token"], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, timeout=60)
    token = (tower_home() / "token").read_text().strip()
    h.test_result("python3 -m scripts.tower token works and exits 0", p.returncode == 0 and p.stdout.strip() == token,
                  repr((p.returncode, p.stdout, p.stderr)))
    p2 = subprocess.run([sys.executable, "-m", "scripts.tower", "bogus"], cwd=str(ROOT), env=env,
                        capture_output=True, text=True, timeout=60)
    h.test_result("python3 -m scripts.tower bogus exits 1 with one stderr line",
                  p2.returncode == 1 and one_line(p2.stderr), repr((p2.returncode, p2.stderr)))


# ---- real socket (skipped where bind is refused) ---------------------------------------------------
def real_socket() -> None:
    try:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.close()
    except OSError as exc:
        print("SKIP: real-socket test (bind refused: %s)" % exc)
        return
    root = mkroot("iota")
    code, out, err = run(up_args("--port", "0", "--repo", "iota", "--repo-root", root))
    m = re.search(r"http://127\.0\.0\.1:(\d+)/#\S+", out)
    h.test_result("real server: up exits 0 and prints the bound (non-zero) port",
                  code == 0 and m is not None and int(m.group(1)) > 0, repr((code, out, err)))


scenario("dry_run", dry_run)
scenario("live_run", live_run)
scenario("url_and_roots", url_and_roots)
scenario("bad_up_args", bad_up_args)
scenario("port_in_use", port_in_use)
scenario("lock_held", lock_held)
scenario("add_cmd", add_cmd)
scenario("add_errors", add_errors)
scenario("status_cmd", status_cmd)
scenario("token_cmd", token_cmd)
scenario("dispatch_errors", dispatch_errors)
scenario("help_cmd", help_cmd)
scenario("add_no_ttl", add_no_ttl)
scenario("thread_error_reported", thread_error_reported)
scenario("module_entry", module_entry)
scenario("real_socket", real_socket)

h.summarize_and_exit()
