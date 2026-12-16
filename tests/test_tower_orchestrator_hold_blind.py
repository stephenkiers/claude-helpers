#!/usr/bin/env python3
"""Tower T11: the orchestrator tick respects flow3 holds; the hold command; hold validation.

Interfaces assumed (from the change's spec):
  scripts.flow3.hold.place(repo, scope, target, reason="", placed_by="human") -> (Hold, bool)
  commands.KINDS["hold"] == ("scope",), payload {scope, target?, reason?, say?}
  Gateway.hold(repo, scope, target, reason, say=None): argv has "hold" and "--epic", "<N>" for scope epic
  A consumed hold command writes $TOWER_HOME/<repo>/receipts/<command id>.json
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-hold-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import commands, flow3cli  # noqa: E402

TOWER = TMP / "tower"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
h = Harness("Tower orchestrator holds")

try:
    from scripts.flow3 import hold  # noqa: E402
    from scripts.tower.orchestrator import Orchestrator  # noqa: E402
except Exception as exc:  # expected before the implementation exists
    h.test_result("hold and orchestrator import", False, repr(exc))
    h.summarize_and_exit()


class Fake:
    """A recording runner; never starts a process."""

    def __init__(self) -> None:
        self.calls: List[Tuple[Any, ...]] = []

    def __call__(self, argv: Any, stdin_bytes: Any, env: Any, timeout: Any, cwd: Any) -> Tuple[int, str, str]:
        self.calls.append((list(argv), stdin_bytes))
        return 0, "", ""


def held_ticket_not_launched() -> None:
    repo, root = "holdrepo", str(TMP / "repos" / "holdrepo")
    fake = Fake()
    gw = flow3cli.Gateway(dry_run=False, runner=fake)
    orch = Orchestrator(repo, root, gw, {"max_running": 5})
    commands.submit(repo, "add", {"issue": 10, "title": "Held one"})
    commands.submit(repo, "add", {"issue": 11, "title": "Free one"})
    hold.place(repo, "ticket", 10, "test")
    summary = orch.tick(NOW)
    launched_argv = [c[0] for c in fake.calls if "run" in c[0]]
    flat = [" ".join(a) for a in launched_argv]
    h.test_result("tick launches the unheld ticket", 11 in summary.get("launched", []), repr(summary))
    h.test_result("tick does not launch the held ticket",
                  10 not in summary.get("launched", []) and not any(" 10 " in " %s " % f for f in flat),
                  repr((summary, flat)))


def hold_command_runs_gateway() -> None:
    repo, root = "holdcmd", str(TMP / "repos" / "holdcmd")
    fake = Fake()
    gw = flow3cli.Gateway(dry_run=False, runner=fake)
    orch = Orchestrator(repo, root, gw, {"max_running": 2})
    cid = commands.submit(repo, "hold", {"scope": "epic", "target": 7, "reason": "freeze"})
    summary = orch.tick(NOW)
    h.test_result("hold command is consumed", cid in summary.get("consumed", []), repr(summary))
    argvs = [c[0] for c in fake.calls]
    ok = any("hold" in a and "--epic" in a and a[a.index("--epic") + 1] == "7" for a in argvs)
    h.test_result("hold epic 7 runs argv with hold --epic 7", ok, repr(argvs))
    receipt = TOWER / repo / "receipts" / ("%s.json" % cid)
    data = json.loads(receipt.read_text()) if receipt.exists() else {}
    h.test_result("hold command writes a receipt naming the command",
                  receipt.exists() and data.get("command") == cid, repr(data))


def validation() -> None:
    bad = [
        ("hold", {"scope": "galaxy", "target": 1}),
        ("hold", {"scope": "ticket"}),
        ("hold", {"scope": "repo", "target": 3}),
        ("release", {"scope": "galaxy", "target": 1}),
        ("release", {"scope": "ticket"}),
        ("release", {"scope": "repo", "target": 3}),
    ]
    good = [
        ("hold", {"scope": "ticket", "target": 5}),
        ("hold", {"scope": "epic", "target": 5, "reason": "r"}),
        ("hold", {"scope": "repo"}),
        ("release", {"scope": "epic", "target": 5}),
        ("release", {"scope": "repo"}),
    ]
    for kind, payload in bad:
        try:
            commands.validate(kind, payload)
            rejected = False
        except ValueError:
            rejected = True
        h.test_result("validate rejects %s %r" % (kind, payload), rejected)
    for kind, payload in good:
        try:
            commands.validate(kind, payload)
            accepted = True
        except ValueError as exc:
            accepted = False
            print(exc)
        h.test_result("validate accepts %s %r" % (kind, payload), accepted)


def scenario(name: str, fn: Any) -> None:
    try:
        fn()
    except Exception:
        h.test_result("%s ran without an unexpected exception" % name, False, traceback.format_exc())


scenario("held ticket", held_ticket_not_launched)
scenario("hold command", hold_command_runs_gateway)
scenario("validation", validation)
h.summarize_and_exit()
