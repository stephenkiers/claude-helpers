#!/usr/bin/env python3
"""
A repair of a red full check at merge that changes a check file asks a person before the merge gate (#1509).

Local provider with a temp bare origin and the fake claude. No network.
Run with: python3 tests/test_flow3_merge_repair_check_files.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-repaircheckfiles-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, engine, gitops, heal, mergegate, questions, runner, stages  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402

h = Harness("flow3 merge repair check files")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]

# The repo's own check script, named by every check command. Red while the branch's x.txt is not "fixed".
CHECK_FILE = "scripts/check.py"
CHECK_PY = '''import sys
from pathlib import Path
x = Path("x.txt")
if x.exists() and x.read_text() != "fixed\\n":
    print("FAILED tests/test_own.py::test_one - assert 1 == 2")
    sys.exit(1)
'''
LOOSENED = CHECK_PY + "# changed by the repair\n"


def parked(name: str) -> "tuple[FlowDir, Path, Dict[str, Any]]":
    """Merge a red ticket whose fixer also edits the check script; return the flow parked on its question."""
    cmd = "python3 " + CHECK_FILE
    yml = ["provider: local", "check:", "  fast: '%s'" % cmd, "  full: '%s'" % cmd,
           "  tests: '%s {files}'" % cmd, "  confirm_red: false", "  sweep_every: 0"]
    origin, clone, wt = TMP / (name + "-origin.git"), TMP / name, TMP / (name + "-wt")
    fresh_repo(TMP, origin, clone, {".claude/flow.yaml": "\n".join(yml) + "\n", CHECK_FILE: CHECK_PY,
                                    "tests/test_own.py": "# own\n"}, set_head=True)
    (origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
    (origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
    flow = FlowDir.create(name, 1, "Add feature X", clone)
    branch = "flow3/1-add-feature-x"
    gitops.create_worktree(clone, wt, branch, "origin/main")
    for key, value in (("worktree", str(wt)), ("branch", branch), ("base", "main")):
        flow.set(key, value)
    (wt / "x.txt").write_text("x\n")
    gitops.commit_all(wt, "Issue #1: Add feature X")
    gitops.push(wt, branch)
    pr = context.build(flow).provider.open_pr(branch, "main", "Add feature X", "body\n\nCloses #1")
    flow.set("pr", pr.number)
    flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X", "head": gitops.head_sha(wt)})
    flow.set_data("plan", {"plan": {"goal": "g", "units": [{"id": "u1", "title": "X", "files": ["x.txt"]}]}})
    flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
    script = TMP / (name + "-script.json")
    script.write_text(json.dumps({"calls": [
        {"role": "fixer", "write_files": {"x.txt": "fixed\n", CHECK_FILE: LOOSENED},
         "output": {"status": "done", "summary": "did it"}}]}))
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)

    run(flow, Event("merge_decision", decision="merge"))

    state = flow.flow_state()
    assert (state.stage, state.status) == ("merge_repair", "waiting_human"), state
    batch = questions.open_batch(flow)
    assert batch is not None and len(batch["cards"]) == 1, batch
    assert CHECK_FILE in json.dumps(batch["cards"][0]), batch
    return flow, wt, batch["cards"][0]


def run(flow: FlowDir, event: Event) -> None:
    table = dict(stages.registry())
    table["ship"] = lambda ctx: StageResult("done", {})  # shipping again is not under test
    engine.run_flow(flow, event, table, context.build)


def reply(flow: FlowDir, card: Dict[str, Any], words: str) -> None:
    questions.apply_reply(context.build(flow), "%s: %s" % (card["id"], words))
    run(flow, Event("answered"))


def option(card: Dict[str, Any], word: str) -> str:
    found: List[str] = [o["id"] for o in card["options"]
                        if o["id"].lower().startswith(word) or o["label"].lower().startswith(word)]
    assert len(found) == 1, (word, card["options"])
    return found[0]


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


@case("T20 a repair that changes a check file asks first, and Allow leads to the merge gate")
def _allowed() -> None:
    flow, wt, card = parked("allow")
    reply(flow, card, option(card, "allow"))
    assert flow.flow_state().status == "merge_gate", flow.flow_state()
    assert (wt / CHECK_FILE).read_text() == LOOSENED


@case("T20 Undo, or an unclear answer, reverts the check file and stops as protected")
def _not_allowed() -> None:
    for name, words in (("undo", None), ("unclear", "hmm, hard to say either way")):
        flow, wt, card = parked(name)
        reply(flow, card, words or option(card, "undo"))
        state = flow.flow_state()
        assert state.status == "stopped" and state.stop is not None and state.stop.cls == "protected", (name, state)
        assert (wt / CHECK_FILE).read_text() == CHECK_PY, name
        assert gitops.git(["show", "HEAD:" + CHECK_FILE], wt).strip() == CHECK_PY.strip(), name


h.summarize_and_exit()
