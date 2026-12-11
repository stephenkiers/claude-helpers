#!/usr/bin/env python3
"""
Tests for heal.write_call when a writing call runs out of turns but made progress: it continues on the
same model (bounded by config.SHORTFALL_CONTINUATIONS), escalates only when a launch made no progress,
and stops with a reason that says how far the unit got. Fake claude binary only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
HOME = TMP / "home"
os.environ["FLOW3_HOME"] = str(HOME)
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import config, context, gitops, heal, runner, schemas  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import CallSpec, FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_counter = {"n": 0}


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """One sandbox: bare origin, clone (also the worktree), and a control dir for the fake claude."""

    def __init__(self, name: str, hard: float = 40.0, soft: float = 15.0) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        yml = ["provider: local", "check:", "  fast: 'true'", "  full: 'true'", "  timeout_secs: 60",
               "budget:", "  soft_usd: %s" % soft, "  hard_usd: %s" % hard]
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        for rel, text in {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n"}.items():
            p = self.clone / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "remote", "set-head", "origin", "main"], self.clone)
        self.flow = FlowDir.create(name, 1, "Progress " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.ctx = context.build(self.flow)
        self._log = self.ctl / "log-none.jsonl"

    def script(self, calls: List[Dict[str, Any]], default: Optional[Dict[str, Any]] = None) -> None:
        _counter["n"] += 1
        path = self.ctl / ("script%d.json" % _counter["n"])
        doc: Dict[str, Any] = {"calls": calls}
        if default is not None:
            doc["default"] = default
        path.write_text(json.dumps(doc))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        self._log = self.ctl / ("log%d.jsonl" % _counter["n"])
        os.environ["FLOW3_FAKE_LOG"] = str(self._log)
        limit = HOME / "limit.json"
        if limit.exists():
            limit.unlink()

    def launches(self) -> List[Dict[str, Any]]:
        if not self._log.exists():
            return []
        return [json.loads(x) for x in self._log.read_text().splitlines() if x.strip()]

    def models(self) -> List[str]:
        return [str(x["model"]) for x in self.launches()]

    def heal_actions(self) -> List[str]:
        return [str(e.get("action")) for e in self.flow.events() if e["kind"] == "heal"]

    def spec(self) -> CallSpec:
        return CallSpec(role="implementer", prompt="implement the unit", schema=schemas.IMPLEMENTER,
                        cwd=self.clone, writes=True, label="unit-1", tools=("Read", "Edit"))


def stop_of(fn: Callable[[], Any]) -> Optional[FlowStop]:
    try:
        fn()
    except FlowStop as stop:
        return stop
    return None


h = Harness("flow3 write progress")
DONE = {"status": "done", "summary": "did it"}
TURNS = {"mode": "max_turns"}
CONT = config.SHORTFALL_CONTINUATIONS
A, B, C = "src/a.py", "src/b.py", "src/c.py"


def turns_writing(*paths: str) -> Dict[str, Any]:
    return {"mode": "max_turns", "write_files": {p: "x = 1\n" for p in paths}}


def done_writing(*paths: str) -> Dict[str, Any]:
    return {"output": DONE, "write_files": {p: "x = 1\n" for p in paths}}


# T1: progress on every launch keeps the same model going until the unit is done
b = Box("t1")
b.script([turns_writing(A), turns_writing(B), done_writing(C)])
r = heal.write_call(b.ctx, b.spec(), [A, B, C], [], "unit 1")
lines = b.launches()
acts = b.heal_actions()
h.test_result("T1: three launches, all on haiku, the result is ok",
              r.ok and len(lines) == 3 and b.models() == ["haiku"] * 3, str(b.models()))
h.test_result("T1: every launch after the first is a fresh session", all(x["resume"] is None for x in lines[1:]))
h.test_result("T1: two 'continuing on the same model' heals and no escalation",
              sum("continuing on the same model" in a for a in acts) == 2
              and not any("retrying once on" in a for a in acts), str(acts))
second = lines[1]["prompt"] if len(lines) > 1 else ""
still = second.split("Still missing:", 1)[1].split("\n\n")[0] if "Still missing:" in second else ""
h.test_result("T1: the second prompt lists what is still missing, not what is written",
              B in still and C in still and A not in still, second[-400:])

# T2: nothing written means escalate once, then stop
b = Box("t2")
b.script([], default=TURNS)
stop = stop_of(lambda: heal.write_call(b.ctx, b.spec(), [A], [], "unit 2"))
h.test_result("T2: two launches (haiku, sonnet), then UnitUnfinished of class implement",
              b.models() == ["haiku", "sonnet"] and isinstance(stop, heal.UnitUnfinished)
              and stop.cls == "implement" and "ran out of turns" in stop.reason, "%s %s" % (b.models(), stop))

# T3: an out-of-bounds write is reverted and does not count as progress
b = Box("t3")
b.script([turns_writing("outside/x.py"), done_writing(A)])
r = heal.write_call(b.ctx, b.spec(), ["src/"], [], "unit 3")
h.test_result("T3: outside file reverted and the second launch is on the stronger model",
              not (b.clone / "outside" / "x.py").exists() and b.models()[:2] == ["haiku", "sonnet"], str(b.models()))

# T4: continuations are bounded
b = Box("t4")
append = {"mode": "max_turns", "run": "mkdir -p src && printf x >> src/a.py"}
b.script([], default=append)
stop = stop_of(lambda: heal.write_call(b.ctx, b.spec(), [A], [], "unit 4"))
h.test_result("T4: 1 + SHORTFALL_CONTINUATIONS launches, all on the first model",
              len(b.launches()) == 1 + CONT and len(set(b.models())) == 1, str(b.models()))
h.test_result("T4: UnitUnfinished names the turns and the continuation count",
              isinstance(stop, heal.UnitUnfinished) and "ran out of turns" in stop.reason
              and str(CONT) in stop.reason, str(stop and stop.reason))

# T5: the hard budget bounds the loop too, outside an admitted stage
b = Box("t5", hard=1.0, soft=0.5)
b.script([], default={"mode": "max_turns", "cost": 0.6, "run": "mkdir -p src && printf x >> src/a.py"})
stop = stop_of(lambda: heal.write_call(b.ctx, b.spec(), [A], [], "unit 5"))
h.test_result("T5: the hard ceiling stops `budget` before the continuations are used up",
              stop is not None and stop.cls == "budget" and len(b.launches()) < 1 + CONT, "%s %s" % (stop, len(b.launches())))

# T6: after an escalation the next continuation stays on the escalated model
b = Box("t6")
b.script([TURNS, turns_writing(A), done_writing(B)])
r = heal.write_call(b.ctx, b.spec(), [A, B], [], "unit 6")
h.test_result("T6: models are haiku, sonnet, sonnet", r.ok and b.models() == ["haiku", "sonnet", "sonnet"], str(b.models()))
b = Box("t6b")
b.script([TURNS, turns_writing(A), TURNS], default=TURNS)
stop = stop_of(lambda: heal.write_call(b.ctx, b.spec(), [A, B], [], "unit 6b"))
h.test_result("T6: no-progress, progress, no-progress stops without a third model",
              isinstance(stop, heal.UnitUnfinished) and b.models() == ["haiku", "sonnet", "sonnet"], str(b.models()))

# T7: partial still escalates once and never continues; blocked ends it at once
b = Box("t7")
partial = {"status": "partial", "summary": "half", "remaining": ["more"]}
b.script([{"output": partial, "write_files": {A: "x = 1\n"}}, {"output": partial, "write_files": {B: "x = 1\n"}},
          done_writing(C)])
stop = stop_of(lambda: heal.write_call(b.ctx, b.spec(), [A, B, C], [], "unit 7"))
h.test_result("T7: status partial twice stops after two launches, no continuation",
              isinstance(stop, heal.UnitUnfinished) and len(b.launches()) == 2 and b.models() == ["haiku", "sonnet"]
              and stop.remaining == ["more"], "%s %s" % (b.models(), stop))
b = Box("t7b")
blocked = {"status": "blocked", "summary": "stuck",
           "blocked": {"reason": "needs another file", "needs": "other_file", "what": "src/other.py"}}
b.script([turns_writing(A), {"output": blocked}, done_writing(B)])
stop = stop_of(lambda: heal.write_call(b.ctx, b.spec(), [A, B], [], "unit 7b"))
h.test_result("T7: blocked after a progress launch raises Blocked with no further launch",
              isinstance(stop, heal.Blocked) and len(b.launches()) == 2, "%s %d" % (stop, len(b.launches())))

# T8: done_when ends the loop when the work is all there
b = Box("t8")
b.script([turns_writing(A), {"mode": "crash"}])


def a_in_head() -> bool:
    try:
        gitops.git(["cat-file", "-e", "HEAD:" + A], b.clone)
        return True
    except gitops.GitError:
        return False


r = heal.write_call(b.ctx, b.spec(), [A], [], "unit 8", done_when=a_in_head)
h.test_result("T8: done_when true after one launch returns a result that ran out of turns",
              len(b.launches()) == 1 and heal.ran_out_of_turns(r), str(len(b.launches())))

# T9: the stop text and `remaining`
b = Box("t9")
b.script([turns_writing(A)], default=TURNS)
stop = stop_of(lambda: heal.write_call(b.ctx, b.spec(), [A, B], [], "unit 9"))
h.test_result("T9: a concrete list says '1 of 2 files written' and names the missing file",
              isinstance(stop, heal.UnitUnfinished) and "1 of 2 files written" in stop.reason and B in stop.reason
              and stop.remaining == [B], str(stop and stop.reason))
b = Box("t9b")
b.script([turns_writing(A)], default=TURNS)
stop = stop_of(lambda: heal.write_call(b.ctx, b.spec(), ["src/"], [], "unit 9b"))
h.test_result("T9: a directory list says 'files changed' and gives no 'N of M'",
              stop is not None and "files changed" in stop.reason and not re.search(r"\d+ of \d+", stop.reason),
              str(stop and stop.reason))

# T10: allowed_status
b = Box("t10")
since = gitops.head_sha(b.clone)
for rel in (A, "other/x.py"):
    p = b.clone / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x = 1\n")
sh(["git", "add", "-A"], b.clone)
sh(["git", "commit", "-q", "-m", "work"], b.clone)
present, missing, concrete = heal.allowed_status(b.clone, [A, B], since)
h.test_result("T10: a concrete list gives (present, missing, True)",
              (list(present), list(missing), concrete) == ([A], [B], True), str((present, missing, concrete)))
for allowed in (["src/"], ["src/*.py"]):
    present, missing, concrete = heal.allowed_status(b.clone, allowed, since)
    h.test_result("T10: %s gives (changed in-bounds paths, [], False)" % allowed[0],
                  (list(present), list(missing), concrete) == ([A], [], False), str((present, missing, concrete)))

if __name__ == "__main__":
    h.summarize_and_exit()
