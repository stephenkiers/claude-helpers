#!/usr/bin/env python3
"""
The events the flow3 merge stage records for ticket metrics: check timings, merge line wait and changed
lines. Local provider with a temp bare origin. No network.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-mgmetrics-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, mergegate, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402
from scripts.workflow import merge_line  # noqa: E402

h = Harness("flow3 mergegate metrics")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]


class Box:
    """A flow on the local provider with a pushed branch and an open PR."""

    def __init__(self, name: str, merge_yaml: Optional[List[str]] = None) -> None:
        yml = ["provider: local", "check:", "  fast: 'true'", "  full: 'true'"]
        if merge_yaml:
            yml += ["merge:"] + ["  " + ln for ln in merge_yaml]
        self.origin = TMP / (name + "-origin.git")
        clone = TMP / name
        fresh_repo(TMP, self.origin, clone, {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n"},
                   set_head=True)
        # The merge gate reads the issue again for its checklist, so the issue has to exist.
        (self.origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
        (self.origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
        self.flow = FlowDir.create(name, 1, "Add feature X", clone)
        branch = "flow3/1-add-feature-x"
        self.wt = TMP / (name + "-wt")
        gitops.create_worktree(clone, self.wt, branch, "origin/main")
        self.flow.set("worktree", str(self.wt))
        self.flow.set("branch", branch)
        self.flow.set("base", "main")
        (self.wt / "x.txt").write_text("x\n")
        gitops.commit_all(self.wt, "Issue #1: Add feature X")
        gitops.push(self.wt, branch)
        self.head = gitops.head_sha(self.wt)
        self.ctx = context.build(self.flow)
        pr = self.ctx.provider.open_pr(branch, "main", "Add feature X", "body\n\nCloses #1")
        self.flow.set("pr", pr.number)
        self.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X", "head": self.head})

    def merged(self) -> bool:
        out = subprocess.run(["git", "ls-tree", "-r", "--name-only", "main"], cwd=str(self.origin), check=True,
                             stdout=subprocess.PIPE, universal_newlines=True).stdout
        return "x.txt" in out.split()

    def events(self, kind: str) -> List[Dict[str, Any]]:
        return [e for e in self.flow.events() if e.get("kind") == kind]


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


@case("T15 a line timeout and then a merge record the line wait, check timings and changed lines")
def _events() -> None:
    b = Box("mm1", ["method: command", "command: 'true'", "pre_merge: ['true']"])

    def timed_out(*_a: Any, **_k: Any) -> Any:
        raise merge_line.LineTimeout("timed out", 12.5, {})

    real_hold = merge_line.hold
    merge_line.hold = timed_out  # type: ignore[assignment]
    stop: Optional[FlowStop] = None
    try:
        mergegate.run(b.ctx)
    except FlowStop as exc:
        stop = exc
    finally:
        merge_line.hold = real_hold  # type: ignore[assignment]
    assert stop is not None and stop.cls == "merge-contended", stop
    waits = b.events("merge_line_wait")
    assert len(waits) == 1, waits
    assert waits[0]["got"] is False and waits[0]["secs"] >= 12.5, waits

    at_handoff: Dict[str, List[Dict[str, Any]]] = {}
    real_run = mergegate._run_command

    def merging_command(ctx: Any, command: str, cwd: Path, mode: str, env: Optional[Dict[str, str]] = None) -> Any:
        if mode == "merge":
            at_handoff["changed"] = b.events("changed_lines")
            at_handoff["waits"] = b.events("merge_line_wait")
        res = real_run(ctx, command, cwd, mode, env=env)
        if mode == "merge":
            ctx.provider.merge_pr(int(b.flow.get("pr")), b.head, "t")
        return res

    mergegate._run_command = merging_command  # type: ignore[assignment]
    try:
        assert mergegate.run(b.ctx).kind == "done"
    finally:
        mergegate._run_command = real_run  # type: ignore[assignment]

    waits = at_handoff["waits"]
    assert len(waits) == 2, waits
    assert waits[-1]["got"] is True and is_number(waits[-1]["secs"]), waits
    changed = at_handoff["changed"]
    assert changed, "no changed_lines event before the merge was handed off"
    assert changed[-1]["at"] == "merge" and changed[-1]["head"] == b.head, changed
    assert "error" not in changed[-1], changed
    for mode in ("pre_merge", "merge"):
        rows = [e for e in b.events("check") if e.get("mode") == mode]
        assert len(rows) == 1, rows
        assert is_number(rows[0].get("duration_secs")), rows
        assert is_number(rows[0].get("queue_wait_secs")), rows
        assert isinstance(rows[0].get("lane"), str) and rows[0]["lane"], rows


@case("T15 a failing changed-lines git call still merges, and the event carries the error")
def _git_fails() -> None:
    b = Box("mm2")
    real_run = subprocess.run

    def failing_numstat(args: Any, *a: Any, **k: Any) -> Any:
        if isinstance(args, (list, tuple)) and "--numstat" in args:
            if k.get("check"):
                raise subprocess.CalledProcessError(128, args, "", "simulated numstat failure")
            text = k.get("universal_newlines") or k.get("text") or k.get("encoding")
            out, err = ("", "simulated numstat failure") if text else (b"", b"simulated numstat failure")
            return subprocess.CompletedProcess(args, 128, out, err)
        return real_run(args, *a, **k)

    subprocess.run = failing_numstat  # type: ignore[assignment]
    try:
        res = mergegate.run(b.ctx)
    finally:
        subprocess.run = real_run  # type: ignore[assignment]
    assert res.kind == "done" and b.merged()
    changed = b.events("changed_lines")
    assert changed, "no changed_lines event"
    assert changed[-1]["at"] == "merge" and changed[-1]["head"] == b.head, changed
    assert changed[-1].get("error"), changed


h.summarize_and_exit()
