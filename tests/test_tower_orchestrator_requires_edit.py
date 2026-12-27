#!/usr/bin/env python3
"""Tower T7: an orchestrator tick applies a set_requires command; a launched row is refused.

Interfaces assumed (from the change's spec):
  commands.KINDS["set_requires"] == ("issue", "requires"); payload {issue: int, requires: list[int]}
  A set_requires on a queued row replaces its requires; on a launched row the command finishes with an
  error (or rejected) status whose detail has the error text, and the row is unchanged.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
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
TMP = Path(temp_dir(prefix="tower-requires-edit-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import commands, flow3cli  # noqa: E402

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
h = Harness("Tower orchestrator set_requires")

try:
    from scripts.flow3 import tickets  # noqa: E402
    from scripts.tower.orchestrator import Orchestrator  # noqa: E402
except Exception as exc:  # expected before the implementation exists
    h.test_result("tickets and orchestrator import", False, repr(exc))
    h.summarize_and_exit()


class Fake:
    """A recording runner; never starts a process."""

    def __init__(self) -> None:
        self.calls: List[Tuple[Any, ...]] = []

    def __call__(self, argv: Any, stdin_bytes: Any, env: Any, timeout: Any, cwd: Any) -> Tuple[int, str, str]:
        self.calls.append((list(argv), stdin_bytes))
        return 0, "", ""


def row_of(repo: str, issue: int) -> dict:
    return next(r for r in tickets.load(repo) if r["issue"] == issue)


def orchestrator(repo: str) -> Orchestrator:
    gw = flow3cli.Gateway(dry_run=False, runner=Fake())
    # max_running 0: the tick consumes commands but launches nothing, so the rows stay as they are
    return Orchestrator(repo, str(TMP / "repos" / repo), gw, {"max_running": 0})


def queued_row_changes() -> None:
    repo = "reqedit"
    tickets.add(repo, 1, "Base")
    tickets.add(repo, 2, "Other")
    tickets.add(repo, 3, "Edited", None, [1])
    cid = commands.submit(repo, "set_requires", {"issue": 3, "requires": [2]})
    summary = orchestrator(repo).tick(NOW)
    h.test_result("set_requires command is consumed", cid in summary.get("consumed", []), repr(summary))
    st = commands.status(repo, cid) or {}
    h.test_result("set_requires on a queued row finishes ok", st.get("status") == "ok", repr(st))
    h.test_result("queued row's requires are replaced", row_of(repo, 3)["requires"] == [2],
                  repr(row_of(repo, 3)))


def launched_row_refused() -> None:
    repo = "reqlaunched"
    tickets.add(repo, 1, "Base")
    tickets.add(repo, 4, "Running", None, [1])
    tickets.mark_launched(repo, 4, NOW)
    cid = commands.submit(repo, "set_requires", {"issue": 4, "requires": []})
    orchestrator(repo).tick(NOW)
    st = commands.status(repo, cid) or {}
    h.test_result("set_requires on a launched row is not ok",
                  st.get("status") in ("error", "rejected"), repr(st))
    h.test_result("the refusal carries the error text", "already launched" in (st.get("detail") or ""), repr(st))
    row = row_of(repo, 4)
    h.test_result("launched row is unchanged", row["requires"] == [1] and row["state"] == "launched", repr(row))


def scenario(name: str, fn: Any) -> None:
    try:
        fn()
    except Exception:
        h.test_result("%s ran without an unexpected exception" % name, False, traceback.format_exc())


scenario("queued row", queued_row_changes)
scenario("launched row", launched_row_refused)
h.summarize_and_exit()
