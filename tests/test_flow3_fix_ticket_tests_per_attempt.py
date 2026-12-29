#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/fix.py: the ticket's own tests run once per fix attempt, with check.per_unit on
and off. The checks are real scripts that log each run; the models are tests/flow3_fake_claude.py.
"""
import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-fix-ticket-tests-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from scripts.flow3 import context, gitops, heal, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix, work  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

# Appends its arguments to <dir>/<name>.log, then answers with the next line of <dir>/<name>.results.
CHECK_PY = '''
import json, pathlib, sys
d, name = pathlib.Path(sys.argv[1]), sys.argv[2]
with open(d / (name + ".log"), "a") as fh:
    fh.write(json.dumps(sys.argv[3:]) + "\\n")
results = d / (name + ".results")
lines = results.read_text().split() if results.exists() else []
results.write_text("\\n".join(lines[1:]))
if lines[:1] == ["fail"]:
    print("FAILED tests/test_added.py::test_one - assert 1 == 2")
    sys.exit(1)
'''
ADDED = "tests/test_added.py"
DONE = {"status": "done", "summary": "did it"}


def sandbox(name: str, per_unit: bool, with_tests: bool) -> Any:
    """A flow that added one test file (no spec tests), with two findings in two files."""
    ctl, clone = TMP / (name + "-ctl"), TMP / name
    ctl.mkdir()
    (ctl / "check.py").write_text(CHECK_PY)
    cmd = "python3 %s/check.py %s " % (ctl, ctl)
    yml = ["provider: local", "check:", "  fast: '%sfast'" % cmd, "  full: '%sfast'" % cmd,
           "  per_unit: %s" % ("true" if per_unit else "false"), "  confirm_red: false"]
    if with_tests:
        yml.append("  tests: '%stests {files}'" % cmd)
    fresh_repo(TMP, TMP / (name + "-origin.git"), clone, {".claude/flow.yaml": "\n".join(yml) + "\n"}, set_head=True)
    flow = FlowDir.create(name, 1, "Ticket " + name, clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    base = gitops.head_sha(clone)
    flow.set_data("worktree", {"base_sha": base})
    (clone / "tests").mkdir()
    (clone / ADDED).write_text("def test_one():\n    assert True\n")
    for args in (["add", "-A"], ["commit", "-q", "-m", "flow work"]):
        subprocess.run(["git"] + args, cwd=str(clone), check=True)
    found = [{"id": i, "lens": "Uncle Bob", "file": f, "line": 1, "severity": "high", "title": i, "detail": i,
              "suggestion": i, "status": "confirmed", "bucket": "doing_it"}
             for i, f in (("r0-1", "src/a.py"), ("r0-2", "src/b.py"))]
    triage = {"doing_it": [{"finding_id": f["id"], "fix": "Do it", "files": [f["file"]]} for f in found],
              "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""}
    flow.set_data("review", {"rounds": [{"round": 0, "from": base, "to": base, "findings": found, "triage": triage,
                                         "measurements": []}], "phase": "done"})
    return context.build(flow), ctl


def run_fix(ctx: Any, ctl: Path, name: str) -> Optional[FlowStop]:
    """One fix stage run. The first verify leaves r0-2 unfixed, so there are two attempts."""
    def unit(label: str, rel: str, text: str) -> Any:
        return {"role": "fixer", "label": label, "write_files": {rel: text}, "output": DONE}

    def verdict(label: str, **ok: bool) -> Any:
        return {"role": "fix_verify", "label": label, "output": {"results": [
            {"finding_id": k.replace("_", "-"), "addressed": v, "evidence": "ev"} for k, v in ok.items()]}}

    calls = [unit("unit-a1-1", "src/a.py", "A = 1\n"), unit("unit-a1-2", "src/b.py", "B = 1\n"),
             verdict("fix-verify-1", r0_1=True, r0_2=False), unit("unit-a2-1", "src/b.py", "B = 2\n"),
             verdict("fix-verify-2", r0_2=True)]
    script = ctl / (name + ".json")
    script.write_text(json.dumps({"calls": calls, "default": {"output": DONE}}))
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
    try:
        fix.run(ctx)
    except FlowStop as exc:
        return exc
    return None


def logged(ctl: Path, name: str) -> List[List[str]]:
    log = ctl / (name + ".log")
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def all_ran_added(ctl: Path) -> bool:
    return all(any(a.endswith(ADDED) for a in run) for run in logged(ctl, "tests"))


h = Harness("flow3 fix ticket tests per attempt")
_REAL_SLEEPS = (heal._sleep, runner._sleep)
heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

# -- per_unit off: green on attempt 1, red twice on attempt 2, then a resume ----------------------
ctx, ctl = sandbox("off", per_unit=False, with_tests=True)
(ctl / "tests.results").write_text("pass\nfail\nfail\n")
stop = run_fix(ctx, ctl, "first")
h.test_result("per_unit off: a ticket test still red after the fixer round stops with 'check'",
              stop is not None and stop.cls == "check", str(stop and (stop.cls, stop.reason)))
counts = (len(logged(ctl, "fast")), len(logged(ctl, "tests")))
h.test_result("per_unit off: one fast check per attempt; the tests run once when green, twice when red",
              counts == (2, 3), "(fast, tests)=%s" % (counts,))
h.test_result("the flow-added test file is what runs", bool(logged(ctl, "tests")) and all_ran_added(ctl),
              str(logged(ctl, "tests")))
checked = ctx.flow.data("fix_progress").get("checked") or []
h.test_result("the stopped attempt is not marked checked", stop is not None and "2" not in checked, str(checked))
stop = run_fix(ctx, ctl, "resume")
h.test_result("a resume runs the tests again and finishes", stop is None and len(logged(ctl, "tests")) == 4,
              "tests=%d stop=%s" % (len(logged(ctl, "tests")), stop and stop.reason))

# -- per_unit on: no check.tests stops with 'config'; once set, the tests run once per attempt ------
ctx, ctl = sandbox("on", per_unit=True, with_tests=False)
stop = run_fix(ctx, ctl, "first")
wanted = ["the ticket's own tests", "check.tests", ADDED] + work.tests_command_hint([ADDED], ctx.repo_root)
h.test_result("no check.tests stops with 'config', naming the file and the fix",
              stop is not None and stop.cls == "config" and all(x in stop.reason for x in wanted),
              str(stop and (stop.cls, stop.reason)))
command = "python3 %s/check.py %s tests {files}" % (ctl, ctl)
ctx = dataclasses.replace(ctx, cfg=dataclasses.replace(ctx.cfg, check_tests=command))
stop = run_fix(ctx, ctl, "resume")
counts = (len(logged(ctl, "fast")), len(logged(ctl, "tests")))
h.test_result("per_unit on: a fast check per unit and none per attempt, the tests once per attempt",
              stop is None and counts == (3, 2) and all_ran_added(ctl),
              "(fast, tests)=%s stop=%s" % (counts, stop and stop.reason))

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
