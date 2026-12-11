#!/usr/bin/env python3
"""
Tower: a merge decision carries the head it was made on, and the orchestrator refuses a stale one.

Fake flow3 state, real throwaway git worktrees, and a fake gateway that only records merge calls.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import shutil
import subprocess
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-headguard-")).resolve()
# A caller's GIT_DIR and friends would point the throwaway repos at a real one.
for key in [k for k in os.environ if k.startswith("GIT_")]:
    del os.environ[key]
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import commands, store  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

TOWER = TMP / "tower"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)

h = Harness("Tower merge head guard")


class FakeGateway:
    def __init__(self) -> None:
        self.merges: List[Tuple[str, int, str, str]] = []
        self.expected: List[Optional[str]] = []

    def merge(self, repo: str, issue: int, action: str, notes: str,
              priority: Optional[str] = None, expect_head: Optional[str] = None) -> Dict[str, Any]:
        self.expected.append(expect_head)
        self.merges.append((repo, issue, action, notes))
        return {"argv": ["merge"], "exit": 0, "stdout": "", "stderr": "", "dry_run": False}


def git(worktree: Path, *args: str) -> str:
    argv = ["git", "-C", str(worktree), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(args)
    return subprocess.run(argv, capture_output=True, text=True, check=True).stdout.strip()


def commit(worktree: Path, message: str) -> str:
    git(worktree, "commit", "-q", "--allow-empty", "-m", message)
    return git(worktree, "rev-parse", "HEAD")


def make_gate(repo: str, issue: int) -> Tuple[FlowDir, Path, str]:
    """A flow at its merge gate whose recorded worktree and ship.head are at one real commit."""
    worktree = TMP / "worktrees" / ("%s-%d" % (repo, issue))
    worktree.mkdir(parents=True)
    git(worktree, "init", "-q")
    head = commit(worktree, "first")
    flow = FlowDir.create(repo, issue, "Gate %d" % issue, TMP / "root")
    flow.set("worktree", str(worktree))
    flow.set_data("ship", {"head": head})
    flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
    flow.event("start", note="fake")
    return flow, worktree, head


def merge(orch: Orchestrator, repo: str, issue: int, flow: FlowDir,
          head: Optional[str] = None, action: str = "merge",
          notes: Optional[str] = None) -> Dict[str, Any]:
    """Submit a merge decision, tick once, return the command's receipt."""
    payload: Dict[str, Any] = {"issue": issue, "action": action, "flow": flow.name}
    if head is not None:
        payload["head"] = head
    if notes is not None:
        payload["notes"] = notes
    cid = commands.submit(repo, "merge", payload)
    orch.tick(NOW)
    receipt = store.read_json(TOWER / repo / "receipts" / ("%s.json" % cid), {})
    return receipt if isinstance(receipt, dict) else {}


def refused(receipt: Dict[str, Any]) -> bool:
    return receipt.get("ok") is False and "decide again" in str(receipt.get("error"))


def setup(repo: str) -> Tuple[FakeGateway, Orchestrator]:
    gw = FakeGateway()
    return gw, Orchestrator(repo, TMP / "repos" / repo, gw, {"max_running": 0})


def moved_branch() -> None:
    repo = "moved"
    gw, orch = setup(repo)
    flow, worktree, decided = make_gate(repo, 1)
    commit(worktree, "added after the decision")
    receipt = merge(orch, repo, 1, flow, decided)
    h.test_result("T1: a merge decided before a new commit is refused with 'decide again'",
                  refused(receipt), repr(receipt))
    h.test_result("T1: the refused merge never reaches the gateway", gw.merges == [], repr(gw.merges))


def matching_head() -> None:
    for repo, length in (("full", None), ("short", 7)):
        gw, orch = setup(repo)
        flow, _, head = make_gate(repo, 2)
        receipt = merge(orch, repo, 2, flow, head[:length])
        h.test_result("T2: a merge with the %s HEAD reaches the gateway" % repo,
                      receipt.get("ok") is True and gw.merges == [(repo, 2, "merge", "")],
                      repr((receipt, gw.merges)))
        h.test_result("T2: the approved %s HEAD is passed on to flow3" % repo,
                      gw.expected == [head[:length]], repr(gw.expected))


def no_head() -> None:
    repo = "nohead"
    gw, orch = setup(repo)
    flow, _, _ = make_gate(repo, 3)
    receipt = merge(orch, repo, 3, flow)
    h.test_result("T3: a merge without head still reaches the gateway",
                  receipt.get("ok") is True and gw.merges == [(repo, 3, "merge", "")],
                  repr((receipt, gw.merges)))


def reshipped() -> None:
    repo = "reship"
    gw, orch = setup(repo)
    flow, worktree, head_a = make_gate(repo, 4)
    flow.set_flow_state(FlowState(stage="implement", status="running"))
    head_b = commit(worktree, "second ship")
    flow.set_data("ship", {"head": head_b})
    flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))

    stale = merge(orch, repo, 4, flow, head_a)
    h.test_result("T4: after a re-ship, a merge with the old head is refused",
                  refused(stale) and gw.merges == [], repr((stale, gw.merges)))
    fresh = merge(orch, repo, 4, flow, head_b)
    h.test_result("T4: after a re-ship, a merge with the new head succeeds",
                  fresh.get("ok") is True and gw.merges == [(repo, 4, "merge", "")],
                  repr((fresh, gw.merges)))


def unreadable_head() -> None:
    repo = "unreadable"
    gw, orch = setup(repo)
    flow, worktree, head = make_gate(repo, 5)
    shutil.rmtree(worktree)
    receipt = merge(orch, repo, 5, flow, head)
    h.test_result("T5: a merge whose worktree head cannot be read is refused",
                  receipt.get("ok") is False and "cannot read the head commit" in str(receipt.get("error")),
                  repr(receipt))
    h.test_result("T5: the unreadable-head merge never reaches the gateway", gw.merges == [], repr(gw.merges))


def recovery_past_moved_branch() -> None:
    repo = "recover"
    gw, orch = setup(repo)
    flow_a, worktree_a, decided_a = make_gate(repo, 6)
    commit(worktree_a, "added after the decision")
    send_back = merge(orch, repo, 6, flow_a, decided_a, action="send_back", notes="redo the tests")
    h.test_result("T6: send back past a moved branch is not refused",
                  send_back.get("ok") is True and (repo, 6, "send_back", "redo the tests") in gw.merges,
                  repr((send_back, gw.merges)))

    flow_b, worktree_b, decided_b = make_gate(repo, 7)
    commit(worktree_b, "added after the decision")
    stop = merge(orch, repo, 7, flow_b, decided_b, action="stop")
    h.test_result("T6: stop past a moved branch is not refused",
                  stop.get("ok") is True and (repo, 7, "stop", "") in gw.merges,
                  repr((stop, gw.merges)))


def scenario(name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception:
        h.test_result("%s ran without an unexpected exception" % name, False, traceback.format_exc())


scenario("moved_branch", moved_branch)
scenario("matching_head", matching_head)
scenario("no_head", no_head)
scenario("reshipped", reshipped)
scenario("unreadable_head", unreadable_head)
scenario("recovery_past_moved_branch", recovery_past_moved_branch)

h.summarize_and_exit()
