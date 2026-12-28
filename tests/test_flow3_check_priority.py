#!/usr/bin/env python3
"""
The flow3 merge stage's full check takes its check-queue turn with the gate priority; an ordinary
flow3 check (fast mode) takes a normal one. The real heal.check, checks.run and check_queue.slot run;
each is wrapped only to record how it was called.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import inspect
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-prio-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    if _key != "CLAUDE_CHECK_QUEUE_DIR":
        del os.environ[_key]
# This suite is about the priority a call carries, not about waiting: no queueing.
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import checks, context, gitops, heal, mergegate  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.workflow import check_queue  # noqa: E402

h = Harness("flow3 check priority")
heal._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


CHECK_PY = '''
import sys
d, mode = sys.argv[1], sys.argv[2]
open(d + "/runs", "a").write(mode + "\\n")
'''


class Box:
    """A local-provider repo with one flow, a worktree holding one commit, and a PR open for it."""

    def __init__(self, name: str) -> None:
        ctl = TMP / (name + "-ctl")
        ctl.mkdir()
        (ctl / "check.py").write_text(CHECK_PY)
        yml = ["provider: local", "check:",
               "  fast: 'python3 %s/check.py %s fast'" % (ctl, ctl),
               "  full: 'python3 %s/check.py %s full'" % (ctl, ctl)]
        origin = TMP / (name + "-origin.git")
        clone = TMP / name
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
        for k, v in (("user.name", "t"), ("user.email", "t@example.invalid")):
            sh(["git", "config", k, v], clone)
        (clone / ".claude").mkdir()
        (clone / ".claude" / "flow.yaml").write_text("\n".join(yml) + "\n")
        (clone / "README.md").write_text("hi\n")
        sh(["git", "add", "-A"], clone)
        sh(["git", "commit", "-q", "-m", "init"], clone)
        sh(["git", "push", "-q", "origin", "main"], clone)
        sh(["git", "remote", "set-head", "origin", "main"], clone)
        # The merge gate reads the issue again for its checklist, so the issue has to exist.
        (origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
        (origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
        self.flow = FlowDir.create(name, 1, "Add feature X", clone)
        branch = "flow3/1-add-feature-x"
        wt = TMP / (name + "-wt")
        gitops.create_worktree(clone, wt, branch, "origin/main")
        self.flow.set("worktree", str(wt))
        self.flow.set("branch", branch)
        self.flow.set("base", "main")
        (wt / "x.txt").write_text("x\n")
        gitops.commit_all(wt, "Issue #1: Add feature X")
        gitops.push(wt, branch)
        self.ctx = context.build(self.flow)
        pr = self.ctx.provider.open_pr(branch, "main", "Add feature X", "body\n\nCloses #1")
        self.flow.set("pr", pr.number)
        self.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X",
                                    "head": gitops.head_sha(wt)})


run_sig = inspect.signature(checks.run)
slot_sig = inspect.signature(check_queue.slot)
real_run = checks.run
real_slot = check_queue.slot
run_calls: List[Dict[str, Any]] = []
slot_calls: List[Dict[str, Any]] = []


def recording_run(*args: Any, **kwargs: Any) -> Any:
    bound = run_sig.bind(*args, **kwargs)
    bound.apply_defaults()
    run_calls.append(dict(bound.arguments))
    return real_run(*args, **kwargs)


def recording_slot(*args: Any, **kwargs: Any) -> Any:
    bound = slot_sig.bind(*args, **kwargs)
    bound.apply_defaults()
    slot_calls.append(dict(bound.arguments))
    return real_slot(*args, **kwargs)


checks.run = recording_run  # type: ignore[assignment]
check_queue.slot = recording_slot  # type: ignore[assignment]


def priorities(calls: List[Dict[str, Any]], key: str, value: str) -> List[Optional[int]]:
    return [c.get("priority") for c in calls if c.get(key) == value]


try:
    # The merge stage: its full check is the merge gate.
    gate_box = Box("p1")
    result = mergegate.run(gate_box.ctx)
    full_runs = priorities(run_calls, "mode", "full")
    full_slots = priorities(slot_calls, "label", "full")
    h.test_result("the merge stage merged", result.kind == "done", str(result.kind))
    h.test_result("the merge stage's full check reaches checks.run with the gate priority",
                  len(full_runs) >= 1 and all(p == check_queue.PRIORITY_GATE for p in full_runs), repr(full_runs))
    h.test_result("the merge stage's full check reaches slot with the gate priority",
                  len(full_slots) >= 1 and all(p == check_queue.PRIORITY_GATE for p in full_slots),
                  repr(full_slots))

    # An ordinary check in a flow: fast mode, normal priority.
    del run_calls[:], slot_calls[:]
    fast_box = Box("p2")
    heal.check(fast_box.ctx, "fast")
    fast_runs = priorities(run_calls, "mode", "fast")
    fast_slots = priorities(slot_calls, "label", "fast")
    h.test_result("an ordinary fast check reaches checks.run with normal priority",
                  len(fast_runs) >= 1 and all(p == check_queue.PRIORITY_NORMAL for p in fast_runs), repr(fast_runs))
    h.test_result("an ordinary fast check reaches slot with normal priority",
                  len(fast_slots) >= 1 and all(p == check_queue.PRIORITY_NORMAL for p in fast_slots),
                  repr(fast_slots))
finally:
    checks.run = real_run  # type: ignore[assignment]
    check_queue.slot = real_slot  # type: ignore[assignment]

h.summarize_and_exit()
