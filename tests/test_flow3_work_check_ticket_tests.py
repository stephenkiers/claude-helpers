#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/work.py check_ticket_tests: the run, the one fixer round and the record it leaves.
heal.run_once is stubbed with scripted results; the fixer is tests/flow3_fake_claude.py.
"""
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-ticket-check-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from scripts.flow3 import checks, context, gitops, heal, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import work  # noqa: E402
from scripts.flow3.types import CheckRun, FlowStop  # noqa: E402

FLOW_YML = "provider: local\ncheck:\n  fast: 'true'\n  full: 'true && true'\n  tests: 'true {files}'\n"
DONE = {"status": "done", "summary": "did it"}
BLOCKED = {"status": "blocked", "summary": "could not",
           "blocked": {"reason": "cannot finish", "needs": "other_file", "what": "tests/test_a.py"}}


def sh(args: List[str], cwd: Path) -> None:
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def commit(repo: Path, files: Dict[str, str], message: str) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", message], repo)


def sandbox(name: str, base: Dict[str, str], change: Dict[str, str]) -> Any:
    """The context of a flow that committed `change` on top of `base`, which is on origin's main."""
    origin, clone = TMP / (name + "-origin.git"), TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    commit(clone, dict(base, **{".claude/flow.yaml": FLOW_YML}), "init")
    sh(["git", "push", "-q", "origin", "main"], clone)
    flow = FlowDir.create(name, 1, "Ticket " + name, clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    flow.set_data("worktree", {"base_sha": gitops.head_sha(clone)})
    commit(clone, change, "flow work")
    return context.build(flow)


def scenario(name: str, results: List[bool], fixer: Dict[str, Any]) -> Any:
    """One check_ticket_tests call: run_once answers `results` in turn, a fixer call answers `fixer`."""
    ctx.flow.set_data("ticket_tests", {})
    script, log = TMP / (name + ".json"), TMP / (name + ".jsonl")
    script.write_text(json.dumps({"calls": [{"role": "fixer", "output": fixer}]}))
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
    os.environ["FLOW3_FAKE_LOG"] = str(log)
    runs: List[str] = []

    def run_once(c: Any, mode: str, command: str) -> CheckRun:
        ok = results[len(runs)] if len(runs) < len(results) else False
        runs.append(command)
        return CheckRun(ok=ok, command=command, mode=mode, exit_code=0 if ok else 1, timed_out=False,
                        duration_secs=0.0, tree=gitops.tree_id(c.worktree), output_path="",
                        trimmed="" if ok else "FAILED tests/test_a.py::test_one")

    heal.run_once = run_once
    got, stop = None, None
    try:
        got = work.check_ticket_tests(ctx, ["src/a.py"])
    except FlowStop as exc:
        stop = exc
    launches = [json.loads(x) for x in log.read_text().splitlines() if x.strip()] if log.exists() else []
    return got, stop, len(runs), len([x for x in launches if x["role"] == "fixer"])


h = Harness("flow3 check_ticket_tests")
_REAL = (heal.run_once, heal._sleep, runner._sleep)
heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

ctx = sandbox("ct-tests", {"src/a.py": "A = 1\n"}, {"tests/test_a.py": "def test_one():\n    assert True\n"})
tree = gitops.tree_id(ctx.worktree)

got, stop, runs, fixers = scenario("green", [True], DONE)
h.test_result("green: one run, no fixer", stop is None and got is not None and got.ok and (runs, fixers) == (1, 0),
              "runs=%d fixers=%d stop=%s" % (runs, fixers, stop))
h.test_result("green: recorded as green", work.ticket_tests_state(ctx) == "green")
used = checks.pass_on_record(ctx.repo, tree, [ctx.cfg.check_fast, ctx.cfg.check_full])
h.test_result("a green ticket-test record is not a pass of the fast or full check", used is None, str(used))

got, stop, runs, fixers = scenario("red-green", [False, True], DONE)
h.test_result("red: one fixer round, then a second run",
              stop is None and got is not None and got.ok and (runs, fixers) == (2, 1),
              "runs=%d fixers=%d stop=%s" % (runs, fixers, stop))
entry = (ctx.flow.data("ticket_tests").get("trees") or {}).get(tree) or {}
h.test_result("red then green with no fixer commit: the same tree is recorded green",
              gitops.tree_id(ctx.worktree) == tree and entry.get("ok") is True, str(entry))

got, stop, runs, fixers = scenario("red-red", [False, False], DONE)
h.test_result("a second red stops with 'check'",
              stop is not None and stop.cls == "check" and (runs, fixers) == (2, 1),
              "runs=%d fixers=%d stop=%s" % (runs, fixers, stop and (stop.cls, stop.reason)))

got, stop, runs, fixers = scenario("blocked", [False], BLOCKED)
h.test_result("a blocked fixer returns the red run",
              stop is None and got is not None and not got.ok and (runs, fixers) == (1, 1),
              "runs=%d fixers=%d got=%r stop=%s" % (runs, fixers, got, stop))
h.test_result("a blocked fixer leaves a red record", work.ticket_tests_state(ctx) == "red")

ctx = sandbox("ct-helper", {"tests/_helpers.py": "X = 1\n"}, {"tests/_helpers.py": "X = 2\n"})
got, stop, runs, fixers = scenario("helper", [True], DONE)
h.test_result("only a helper changed: no command runs and the result is None",
              stop is None and got is None and (runs, fixers) == (0, 0), "runs=%d got=%r stop=%s" % (runs, got, stop))

# -- a group of helper modules in which the runner finds no tests ------------------------------
HELPER = "tests/test_support.py"
REAL = "tests/test_real.py"
ctx = sandbox("ct-only-helper", {"src/a.py": "A = 1\n"},
              {HELPER: "def build():\n    return 1\n", REAL: "def test_one():\n    assert True\n"})


def grouped(files: List[str], exit_code: int, output: str) -> CheckRun:
    """run_ticket_tests on `files` when the runner exits with `exit_code` and prints `output`."""
    def run_once(c: Any, mode: str, command: str) -> CheckRun:
        return CheckRun(ok=False, command=command, mode=mode, exit_code=exit_code, timed_out=False,
                        duration_secs=0.0, tree=gitops.tree_id(c.worktree), output_path="", trimmed=output)

    heal.run_once = run_once
    return work.run_ticket_tests(ctx, files)[0]


NONE_RAN = "no tests ran in 0.01s"
h.test_result("helper only, no tests collected: not a red, and it is recorded as green",
              grouped([HELPER], 5, NONE_RAN).ok and work.ticket_tests_state(ctx, [HELPER]) == "green")
h.test_result("helper only, a real failure stays red", not grouped([HELPER], 1, "ImportError").ok)
h.test_result("helper only, exit 5 with other output stays red", not grouped([HELPER], 5, "boom").ok)
h.test_result("a file that defines a test and collected nothing stays red",
              not grouped([HELPER, REAL], 5, NONE_RAN).ok)
ctx.flow.set_data("spec_tests", {"files": [HELPER]})
h.test_result("a spec file that collected nothing stays red", not grouped([HELPER], 5, NONE_RAN).ok)

if __name__ == "__main__":
    heal.run_once, heal._sleep, runner._sleep = _REAL
    h.summarize_and_exit()
