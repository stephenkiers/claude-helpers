#!/usr/bin/env python3
"""
Tests for scripts/flow3/heal.py: every row of the PLAN.md section 5 table, bounded and recorded.
No real model is called: FLOW3_CLAUDE_BIN is tests/flow3_fake_claude.py, scripted per scenario.

PLAN.md section 12 (last month's hard stops) mapped to the tests below (group names appear in the
test names printed by this file):

  Machinery (28%): malformed output / bad structured output
      schema: bad output then resume succeeds; schema: twice bad stops runner;
      transient: argument error stops at once; transient: unknown model (404) stops at once
  Environment: branch behind base blocking the check (base-stale)
      base-stale: behind and clean merges; base-stale: conflict resolved by the resolver and checked;
      base-stale: unresolved conflict stops and leaves the old head; base-stale: resolved but red check
  Environment: check timeout
      environment: timeout re-run once passes; environment: timeout twice stops
  Environment: cleanup failing after a merge
      cleanup: fails once; cleanup: fails twice gives a warning and never raises
  Environment: missing dependency
      environment: missing module runs install once; environment: no install configured stops
  Work failed: fix loop exhausted
      check-work: fixer round 1 fixes; round 2 fixes; neither fixes stops check; red run returned
  Work failed: implementer delivered part of a unit
      unit-shortfall: max turns keeps partial work and retries on the stronger model;
      unit-shortfall: second shortfall stops implement; unit-shortfall: status partial path
  Test-edit approval / out-of-unit edits (protected)
      protected: reverted and retried; protected: twice stops; protected: outside allowed counts
  No reason recorded: every stop raised in this suite has a non-empty reason (final tests), and
      tried is non-empty wherever a heal was attempted
  Also: limit, denied, check-flaky, budget (hard and soft), pure classification
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
HOME = TMP / "home"
os.environ["FLOW3_HOME"] = str(HOME)
FAKE = ROOT / "tests" / "flow3_fake_claude.py"
os.environ["FLOW3_CLAUDE_BIN"] = str(FAKE)
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import checks, context, gitops, heal, runner, schemas  # noqa: E402
from scripts.flow3.steps import work  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import CallResult, CallSpec, CheckRun, FlowStop  # noqa: E402

h = Harness("flow3 heal")
SLEEPS: List[float] = []
RUNNER_SLEEPS: List[float] = []
_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: SLEEPS.append(s)  # type: ignore[assignment]
runner._sleep = lambda s: RUNNER_SLEEPS.append(s)  # type: ignore[assignment]
STOPS: List[FlowStop] = []
_counter = {"n": 0}


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


CHECK_PY = '''
import sys, time, os
d = sys.argv[1]
with open(d + "/runs", "a") as fh:
    fh.write("x\\n")
lines = []
if os.path.exists(d + "/results"):
    lines = [x for x in open(d + "/results").read().split("\\n") if x]
cur = lines.pop(0) if lines else "pass"
open(d + "/results", "w").write("\\n".join(lines) + "\\n")
if cur == "pass":
    sys.exit(0)
if cur == "fail":
    print("FAILED tests/test_a.py::test_one - assert 1 == 2")
    sys.exit(1)
if cur == "dep":
    print("ModuleNotFoundError: No module named 'foo'")
    sys.exit(1)
if cur == "specdep":
    print("ERROR tests/test_new.py\\nModuleNotFoundError: No module named 'pytest'")
    sys.exit(1)
if cur == "speclocal":
    print("ERROR tests/test_new.py\\nModuleNotFoundError: No module named 'src.newmod'")
    sys.exit(1)
if cur == "slow":
    time.sleep(30)
if cur == "127":
    sys.exit(127)
sys.exit(1)
'''


class Box:
    """One sandbox: bare origin, clone (also the worktree), control dir for the scripted check and fake."""

    def __init__(self, name: str, files: Optional[Dict[str, str]] = None, install: bool = False,
                 timeout: int = 60, protected: Optional[List[str]] = None, soft: float = 15.0,
                 hard: float = 40.0, fmt: Optional[str] = None, hooks: bool = True,
                 confirm: Optional[str] = None) -> None:
        self.name = name
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        (self.ctl / "install.sh").write_text('echo ran >> "%s/install.log"\n' % self.ctl)
        check = "python3 %s/check.py %s" % (self.ctl, self.ctl)
        yml = ["provider: local", "check:", "  fast: '%s'" % check, "  full: '%s'" % check,
               "  timeout_secs: %d" % timeout] + (["  confirm_red: %s" % confirm] if confirm is not None else []) + [
            "budget:", "  soft_usd: %s" % soft, "  hard_usd: %s" % hard]
        if install:
            yml.append("install: 'sh %s/install.sh'" % self.ctl)
        if protected:
            yml.append("protected_paths: [%s]" % ", ".join(protected))
        if fmt:
            yml.append("format: '%s'" % fmt)
        if not hooks:
            yml.append("commit_hooks: false")
        base = {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n"}
        base.update(files or {})
        self.origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        fresh_repo(TMP, self.origin, self.clone, base, set_head=True)  # flow.yaml embeds this case's ctl path
        self.flow = FlowDir.create(name, 1, "Heal " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.ctx = context.build(self.flow)

    # -- the scripted check
    def results(self, *lines: str) -> None:
        (self.ctl / "results").write_text("\n".join(lines) + "\n")

    def runs(self) -> int:
        p = self.ctl / "runs"
        return len(p.read_text().split()) if p.exists() else 0

    def installs(self) -> int:
        p = self.ctl / "install.log"
        return len(p.read_text().split()) if p.exists() else 0

    # -- the scripted fake claude
    def script(self, calls: List[Dict[str, Any]], default: Optional[Dict[str, Any]] = None) -> None:
        _counter["n"] += 1
        path = self.ctl / ("script%d.json" % _counter["n"])
        doc: Dict[str, Any] = {"calls": calls}
        if default is not None:
            doc["default"] = default
        path.write_text(json.dumps(doc))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        log = self.ctl / ("log%d.jsonl" % _counter["n"])
        os.environ["FLOW3_FAKE_LOG"] = str(log)
        self._log = log
        SLEEPS[:] = []
        RUNNER_SLEEPS[:] = []
        limit = HOME / "limit.json"
        if limit.exists():
            limit.unlink()

    def launches(self) -> List[Dict[str, Any]]:
        if not self._log.exists():
            return []
        return [json.loads(x) for x in self._log.read_text().splitlines() if x.strip()]

    def heals(self, cls: str) -> List[Dict[str, Any]]:
        return [e for e in self.flow.events() if e["kind"] == "heal" and e.get("cls") == cls]

    def head(self) -> str:
        return gitops.head_sha(self.clone)

    def log_subjects(self) -> List[str]:
        return sh(["git", "log", "--format=%s"], self.clone).splitlines()


def judge_spec(box: Box, **kw: Any) -> CallSpec:
    base: Dict[str, Any] = dict(role="judge", prompt="decide", schema=schemas.JUDGE, cwd=box.clone, label="t")
    base.update(kw)
    return CallSpec(**base)


def work_spec(box: Box, **kw: Any) -> CallSpec:
    base: Dict[str, Any] = dict(role="implementer", prompt="implement the unit", schema=schemas.IMPLEMENTER,
                                cwd=box.clone, writes=True, label="unit-1", tools=("Read", "Edit"))
    base.update(kw)
    return CallSpec(**base)


def expect_stop(fn: Callable[[], Any], cls: str, tried: bool = True) -> Optional[FlowStop]:
    try:
        fn()
    except FlowStop as stop:
        STOPS.append(stop)
        if stop.cls != cls:
            return None
        if tried and not stop.tried:
            return None
        return stop
    return None


GOOD_JUDGE = {"verdict": "code_wrong", "reason": "r"}
DONE = {"status": "done", "summary": "did it"}


# =============================================================================================
# Pure classification
# =============================================================================================

def res(**kw: Any) -> CallResult:
    base: Dict[str, Any] = dict(ok=False, role="judge", model="haiku", parsed=True, exit_code=1)
    base.update(kw)
    return CallResult(**base)


_spec_r = CallSpec(role="judge", prompt="p", schema={}, cwd=Path("."))
_spec_w = CallSpec(role="implementer", prompt="p", schema={}, cwd=Path("."), writes=True)


def cls_of(r: CallResult, spec: CallSpec = _spec_r) -> Optional[str]:
    f = heal.classify_call(r, spec)
    return f.cls if f else None


h.test_result("classify: good call is None", cls_of(res(ok=True, exit_code=0)) is None)
h.test_result("classify: good call with denials is None",
              cls_of(res(ok=True, exit_code=0, permission_denials=({"tool_name": "Bash"},))) is None)
den = heal.classify_call(res(permission_denials=({"tool_name": "Bash", "tool_input": {"command": "rm -rf x"}},)),
                         _spec_r)
h.test_result("classify: failed call with denial names the command",
              den is not None and den.cls == "denied" and "rm -rf x" in den.reason)
den2 = heal.classify_call(res(permission_denials=({"tool_name": "WebFetch", "tool_input": {}},)), _spec_r)
h.test_result("classify: denial falls back to tool name", den2 is not None and "WebFetch" in den2.reason)
h.test_result("classify: rate_limit status rejected is limit",
              cls_of(res(rate_limit={"status": "rejected"})) == "limit")
h.test_result("classify: allowed_warning alone is not a limit",
              cls_of(res(rate_limit={"status": "allowed_warning"}, parsed=False)) == "transient")
h.test_result("classify: 429 and 529 are limit",
              cls_of(res(api_error_status=429, is_error=True)) == "limit"
              and cls_of(res(api_error_status=529, is_error=True)) == "limit")
h.test_result("classify: limit wording in text or stderr",
              cls_of(res(result_text="You hit the Usage Limit", is_error=True)) == "limit"
              and cls_of(res(parsed=False, stderr="server overloaded")) == "limit")
argerr = heal.classify_call(res(parsed=False, stderr="Error: --json-schema is not valid JSON: x"), _spec_r)
h.test_result("classify: argument error is non-retryable transient",
              argerr is not None and argerr.cls == "transient" and argerr.detail.get("no-retry") is True)
f404 = heal.classify_call(res(is_error=True, api_error_status=404, terminal_reason="api_error"), _spec_r)
h.test_result("classify: 4xx other than 429 is non-retryable",
              f404 is not None and f404.cls == "transient" and f404.detail.get("no-retry") is True)
h.test_result("classify: max turns is shortfall for writers, transient for readers",
              cls_of(res(subtype="error_max_turns", is_error=True, terminal_reason="max_turns"), _spec_w)
              == "unit-shortfall"
              and cls_of(res(subtype="error_max_turns", is_error=True, terminal_reason="max_turns"))
              == "transient")
h.test_result("classify: timeout, signal exit, empty, no session, 5xx are transient",
              cls_of(res(timed_out=True, parsed=False)) == "transient"
              and cls_of(res(exit_code=143, parsed=False)) == "transient"
              and cls_of(res(parsed=False, exit_code=1)) == "transient"
              and cls_of(res(parsed=False, stderr="No conversation found with session ID: x")) == "transient"
              and cls_of(res(is_error=True, api_error_status=503)) == "transient")
h.test_result("classify: schema errors on a clean result are schema",
              cls_of(res(exit_code=0, schema_errors=("no structured output returned",))) == "schema")
h.test_result("classify: is_error beats a success subtype",
              cls_of(res(subtype="success", is_error=True, terminal_reason="api_error", api_error_status=404))
              == "transient")
h.test_result("backoff doubles and caps at 1800",
              [heal._limit_wait(res(), n) for n in range(7)] == [60, 120, 240, 480, 960, 1800, 1800])
h.test_result("path_violations: protected, outside allowed, empty allowed",
              heal.path_violations(["src/a.py", "locked/x", "docs/y"], ["src/"], ["locked/"]) == ["locked/x", "docs/y"]
              and heal.path_violations(["src/a.py", "locked/x"], [], ["locked/"]) == ["locked/x"]
              and heal.path_violations(["a", "b"], [], []) == [])

# =============================================================================================
# limit
# =============================================================================================

box = Box("lim")
past = int(time.time()) - 100
box.script([{"mode": "limit", "resets_at": past}, {"output": GOOD_JUDGE}])
r = heal.call(box.ctx, judge_spec(box))
h.test_result("limit: waits then succeeds (one wait, two launches)",
              r.ok and SLEEPS == [60] and len(box.launches()) == 2, str(SLEEPS))
h.test_result("limit: heal event recorded", len(box.heals("limit")) == 1)

box.script([{"mode": "limit", "resets_at": past}] * 3 + [{"output": GOOD_JUDGE}])
r = heal.call(box.ctx, judge_spec(box))
h.test_result("limit: backoff 60, 120, 240", r.ok and SLEEPS == [60, 120, 240] and len(box.launches()) == 4,
              str(SLEEPS))

box.script([{"mode": "limit", "resets_at": int(time.time()) + 500}, {"output": GOOD_JUDGE}])
r = heal.call(box.ctx, judge_spec(box))
h.test_result("limit: waits until resetsAt when it is in the future",
              r.ok and len(SLEEPS) == 1 and 400 < SLEEPS[0] <= 500, str(SLEEPS))

os.environ["FLOW3_LIMIT_CEILING_SECS"] = "100"
box.script([], default={"mode": "limit", "resets_at": past})
stop = expect_stop(lambda: heal.call(box.ctx, judge_spec(box)), "limit")
h.test_result("limit: exceeding the ceiling stops `limit` after bounded waits",
              stop is not None and SLEEPS == [60] and len(box.launches()) == 2 and stop.evidence is not None,
              "%s %s" % (SLEEPS, stop))
h.test_result("limit: note_limit wrote the shared back-off", runner.limit_wait_remaining() > 0)
h.test_result("limit: a stop past the ceiling carries the shared back-off's end as resets_at (#984)",
              stop is not None and stop.resets_at is not None and abs(stop.resets_at - runner.limit_until()) < 1e-6,
              repr(getattr(stop, "resets_at", None)))
far = int(time.time()) + 3 * 3600
box.script([], default={"mode": "limit", "resets_at": far})
stop = expect_stop(lambda: heal.call(box.ctx, judge_spec(box)), "limit", tried=False)
h.test_result("limit: a stop past the ceiling carries the call's resetsAt (#984)",
              stop is not None and stop.resets_at == float(far) and SLEEPS == [],
              "%s %s" % (SLEEPS, getattr(stop, "resets_at", None)))
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

# =============================================================================================
# transient (and section 12 "Machinery": argument and model errors)
# =============================================================================================

box.script([{"mode": "crash"}, {"output": GOOD_JUDGE}])
r = heal.call(box.ctx, judge_spec(box, resume_session="S0"))
lines = box.launches()
h.test_result("transient: crash then success, retried in a fresh session",
              r.ok and len(lines) == 2 and lines[0]["resume"] == "S0" and lines[1]["resume"] is None)

box.script([{"mode": "crash"}, {"mode": "crash"}, {"output": GOOD_JUDGE}])
stop = expect_stop(lambda: heal.call(box.ctx, judge_spec(box)), "runner")
h.test_result("transient: two crashes stop `runner` after exactly two launches",
              stop is not None and len(box.launches()) == 2 and stop.reason, str(stop))

box.script([{"mode": "empty", "exit": 1, "stderr": "Error: --json-schema is not valid JSON: x"},
            {"output": GOOD_JUDGE}])
stop = expect_stop(lambda: heal.call(box.ctx, judge_spec(box)), "runner", tried=False)
h.test_result("transient: argument error stops `runner` with one launch",
              stop is not None and len(box.launches()) == 1 and "bad argument" in stop.reason, str(stop))

box.script([{"mode": "api_error", "status": 404}, {"output": GOOD_JUDGE}])
stop = expect_stop(lambda: heal.call(box.ctx, judge_spec(box)), "runner", tried=False)
h.test_result("transient: unknown model (404) stops `runner` with one launch",
              stop is not None and len(box.launches()) == 1 and "404" in stop.reason, str(stop))

box.script([{"mode": "empty", "exit": 1, "stderr": "No conversation found with session ID: Z"},
            {"output": GOOD_JUDGE}])
r = heal.call(box.ctx, judge_spec(box, resume_session="Z"))
h.test_result("transient: unknown session on resume retries fresh",
              r.ok and box.launches()[1]["resume"] is None)

# =============================================================================================
# schema
# =============================================================================================

bad = {"verdict": "nonsense", "reason": "r"}
box.script([{"output": bad, "session_id": "S-bad"}, {"output": GOOD_JUDGE, "session_id": "S-bad"}])
r = heal.call(box.ctx, judge_spec(box))
lines = box.launches()
h.test_result("schema: bad output then a resume carrying the session id succeeds",
              r.ok and len(lines) == 2 and lines[1]["resume"] == "S-bad"
              and "did not match" in lines[1]["prompt"] and "verdict" in lines[1]["prompt"], str(lines[-1:]))

box.script([{"output": bad, "session_id": "S-bad"}, {"output": bad, "session_id": "S-bad"},
            {"output": GOOD_JUDGE}])
stop = expect_stop(lambda: heal.call(box.ctx, judge_spec(box)), "runner")
h.test_result("schema: twice bad stops `runner` after two launches",
              stop is not None and len(box.launches()) == 2, str(stop))

box.script([{"mode": "no_output"}, {"output": GOOD_JUDGE}])
r = heal.call(box.ctx, judge_spec(box))
h.test_result("schema: a success with no structured output is resumed once", r.ok and len(box.launches()) == 2)

# =============================================================================================
# denied
# =============================================================================================

box.script([{"mode": "denied", "output": bad}, {"output": GOOD_JUDGE}])
stop = expect_stop(lambda: heal.call(box.ctx, judge_spec(box)), "permission", tried=False)
h.test_result("denied: failed call with a denial stops `permission` naming the command, one launch",
              stop is not None and "rm -rf x" in stop.reason and len(box.launches()) == 1, str(stop))
box.script([{"mode": "denied", "output": GOOD_JUDGE}])
r = heal.call(box.ctx, judge_spec(box))
ev = [e for e in box.flow.events() if e["kind"] == "denied-tolerated"]
h.test_result("denied: a good call with a denial is tolerated and recorded",
              r.ok and len(ev) == 1 and ev[0]["commands"] == ["rm -rf x"], str(ev))

# =============================================================================================
# budget
# =============================================================================================

b2 = Box("budhard", hard=2.0, soft=1.0)
b2.flow.event("call", cost_usd=5.0)
b2.script([{"output": GOOD_JUDGE}])
stop = expect_stop(lambda: heal.call(b2.ctx, judge_spec(b2)), "budget", tried=False)
h.test_result("budget: hard ceiling stops `budget` with zero launches",
              stop is not None and len(b2.launches()) == 0 and stop.reason, str(stop))

b3 = Box("budsoft", hard=100.0, soft=0.5)
b3.flow.event("call", cost_usd=0.6)
b3.script([], default={"output": GOOD_JUDGE})
heal.call(b3.ctx, judge_spec(b3))
heal.call(b3.ctx, judge_spec(b3))
soft = [e for e in b3.flow.events() if e["kind"] == "budget_soft"]
h.test_result("budget: soft threshold writes exactly one event and continues",
              len(soft) == 1 and len(b3.launches()) == 2, str(soft))

b4 = Box("budstage", hard=2.0, soft=1.0)
b4.script([], default={"output": GOOD_JUDGE})
heal.admit_stage(b4.flow, "implement", 2.0)
b4.flow.event("call", cost_usd=2.4)  # over the ceiling, under the ceiling plus 25% (#940)
r = heal.call(b4.ctx, judge_spec(b4))
heal.admit_stage(b4.flow, "implement", 2.0)  # a resume of the same stage keeps it
heal.call(b4.ctx, judge_spec(b4))
h.test_result("budget: a stage that started under the ceiling finishes over it",
              r.ok and len(b4.launches()) == 2, str(b4.launches()))
heal.end_stage(b4.flow)
heal.admit_stage(b4.flow, "review", 2.0)
stop = expect_stop(lambda: heal.call(b4.ctx, judge_spec(b4)), "budget", tried=False)
h.test_result("budget: the next stage stops", stop is not None and len(b4.launches()) == 2, str(stop))

# #940: an admitted stage stops once its spend reaches the ceiling plus 25%.
b5 = Box("budstagecap", hard=2.0, soft=1.0)
b5.script([], default={"output": GOOD_JUDGE})
heal.admit_stage(b5.flow, "implement", 2.0)
b5.flow.event("call", cost_usd=2.49)
r5 = heal.call(b5.ctx, judge_spec(b5))
b5.flow.event("call", cost_usd=0.01)
stop5 = expect_stop(lambda: heal.call(b5.ctx, judge_spec(b5)), "budget", tried=False)
h.test_result("#940: an admitted stage under the ceiling plus 25% calls; at it, it stops before the call",
              r5.ok and stop5 is not None and len(b5.launches()) == 1 and "2.50 USD" in stop5.reason
              and "implement" in stop5.reason and "flow.yaml" in stop5.reason, "%s %s" % (b5.launches(), stop5))

# #940: every budget check, admission and stop names the ceiling in force and where it was set.
budget_checks = [e for e in b4.flow.events() if e["kind"] == "budget_check"]
admits = [e for e in b4.flow.events() if e["kind"] == "budget_admit"]
h.test_result("#940: each budget check logs the ceiling in force and its source",
              len(budget_checks) == 3 and all(e.get("hard_usd") == 2.0 and "flow.yaml" in str(e.get("source"))
                                              for e in budget_checks)
              and [e.get("admitted_stage") for e in budget_checks] == ["implement", "implement", ""], str(budget_checks))
h.test_result("#940: each stage admission logs the ceiling, its source and the decision",
              [(e.get("stage"), e.get("admitted"), e.get("hard_usd")) for e in admits]
              == [("implement", True, 2.0), ("review", False, 2.0)], str(admits))
h.test_result("#940: the budget stop names where its ceiling was set",
              stop is not None and "flow.yaml" in stop.reason and "2.00 USD" in stop.reason, str(stop))

# =============================================================================================
# environment
# =============================================================================================

e1 = Box("env1", install=True)
e1.results("dep", "pass")
run = heal.check(e1.ctx, "fast")
h.test_result("environment: missing module runs install once, re-runs, green",
              run.ok and e1.installs() == 1 and e1.runs() == 2 and len(e1.heals("environment")) >= 1)

e2 = Box("env2")
e2.results("dep", "pass")
stop = expect_stop(lambda: heal.check(e2.ctx, "fast"), "environment", tried=False)
h.test_result("environment: no install configured stops `environment` without re-running",
              stop is not None and e2.runs() == 1 and stop.evidence is not None and stop.reason, str(stop))

e3 = Box("env3", install=True)
e3.results("dep", "dep")
stop = expect_stop(lambda: heal.check(e3.ctx, "fast"), "environment")
h.test_result("environment: still failing after install stops (install ran once, check twice)",
              stop is not None and e3.installs() == 1 and e3.runs() == 2, str(stop))

e4 = Box("env4", timeout=1)
e4.results("slow", "pass")
run = heal.check(e4.ctx, "fast")
h.test_result("environment: timeout re-run once passes", run.ok and e4.runs() == 2)

e5 = Box("env5", timeout=1)
e5.results("slow", "slow", "pass")
stop = expect_stop(lambda: heal.check(e5.ctx, "fast"), "environment")
h.test_result("environment: timeout twice stops `environment` after exactly two runs",
              stop is not None and e5.runs() == 2 and "timed out" in stop.reason, str(stop))

e6 = Box("env6", install=True)
e6.results("127", "pass")
run = heal.check(e6.ctx, "fast")
h.test_result("environment: exit 127 is treated as a missing tool", run.ok and e6.installs() == 1)

e7 = Box("env7", files={"src/__init__.py": ""})
e7.flow.set("protected", ["tests/test_new.py"])
e7.results("specdep", "pass")
stop = expect_stop(lambda: heal.check(e7.ctx, "fast"), "environment", tried=False)
h.test_result("environment: a spec test importing a library that is not installed stops, naming it",
              stop is not None and "pytest" in stop.reason and e7.runs() == 1, str(stop))

e8 = Box("env8", files={"src/__init__.py": ""})
e8.flow.set("protected", ["tests/test_new.py"])
e8.flow.set_data("plan", {"plan": {"units": [{"id": "u1", "files": ["src/newmod.py"]}]}})
e8.results("speclocal", "speclocal")
run = heal.check(e8.ctx, "fast", fixer=None, raise_on_fail=False)
h.test_result("check-work: a spec test that cannot import the project's own unwritten module is work",
              not run.ok and not e8.heals("environment") and e8.installs() == 0, str(e8.flow.events()[-3:]))

# classify_check, pure
fr = CheckRun(ok=False, command="c", mode="fast", exit_code=1, timed_out=False, duration_secs=0.1, tree="t",
              output_path="/nonexistent", trimmed="FAILED tests/x.py::t1\nFAIL other\n")
okr = CheckRun(ok=True, command="c", mode="fast", exit_code=0, timed_out=False, duration_secs=0.1, tree="t",
               output_path="", trimmed="")
named = CheckRun(**{**fr.__dict__, "trimmed": "\x1b[31m(fail)\x1b[0m suite > T1: emits once [40.01ms]\n"
                                              "FAILED tests/x.py::t2\n" + "".join("FAIL t%d\n" % i for i in range(5))})
ft = heal.failing_text(named)
h.test_result("failing_text names the failed tests without colour codes or timings, and counts the rest",
              ft.startswith("Failing: ") and "suite > T1: emits once" in ft and "40.01ms" not in ft
              and "\x1b" not in ft and "more." in ft, ft)
h.test_result("failing_text is empty for a green run or a red that names no test",
              heal.failing_text(okr) == "" and heal.failing_text(CheckRun(**{**fr.__dict__, "trimmed": "boom\n"})) == "")
summary_log = ("# t.py\n\u2717 leaker_case.py wrote under the real-telemetry path: x\n"
               "======\nAGGREGATE SUMMARY\n======\nSuites run:    3\nSuites failed: 1\n  \u2717 test_real_one.py\n")
h.test_result("failing tests come from the suite summary, not from a self-test's cross-marked line (#717)",
              heal._failing_tests(summary_log) == ["test_real_one.py"], str(heal._failing_tests(summary_log)))
h.test_result("without a suite summary every failure line still counts",
              heal._failing_tests("\u2717 a\nFAIL b\n") == ["a", "b"])
h.test_result("classify_check: flaky, work, timeout",
              heal.classify_check(fr, okr).cls == "check-flaky"
              and heal.classify_check(fr, None).cls == "check-work"
              and heal.classify_check(fr, fr).cls == "check-work"
              and heal.classify_check(CheckRun(**{**fr.__dict__, "timed_out": True}), None).cls == "environment"
              and heal.classify_check(fr, okr).detail["tests"] == ["tests/x.py::t1", "other"])

# failing_text at the name cap: never more than 10 names, and it says the count is a floor
many_failures = CheckRun(**{**fr.__dict__, "trimmed": "".join("FAILED tests/x.py::t%d\n" % i for i in range(12))})
ft_many = heal.failing_text(many_failures)
h.test_result("failing_text at the name cap names at most 10 tests and says 'and at least N more'",
              "and at least 6 more" in ft_many and "tests/x.py::t3" in ft_many
              and "tests/x.py::t4" not in ft_many, ft_many)

# failure_text (#696): a red that names no test, such as a mypy or ruff error list, names its first errors;
# failing_text keeps meaning "tests failed", and a red that names tests reads exactly as failing_text does.
mypy_red = CheckRun(**{**fr.__dict__, "trimmed": "scripts/a.py:3: error: Name \"x\" is not defined  [name-defined]\n"
                                                "Found 1 error in 1 file (checked 9 source files)\n"})
ruff_red = CheckRun(**{**fr.__dict__, "trimmed": "scripts/a.py:1:8: F401 [*] `os` imported but unused\nFound 1 error.\n"})
h.test_result("failure_text names a mypy red's first errors, and failing_text stays empty for it",
              heal.failure_text(mypy_red) == "First errors: scripts/a.py:3: error: Name \"x\" is not defined  [name-defined]."
              and heal.failing_text(mypy_red) == "", heal.failure_text(mypy_red))
h.test_result("failure_text names a ruff red's first errors",
              heal.failure_text(ruff_red) == "First errors: scripts/a.py:1:8: F401 [*] `os` imported but unused.",
              heal.failure_text(ruff_red))
both_red = CheckRun(**{**named.__dict__, "trimmed": named.trimmed + "scripts/a.py:3: error: bad\n"})
h.test_result("failure_text with test names and error lines is the test-name text, unchanged",
              heal.failure_text(both_red) == heal.failing_text(both_red) == ft, heal.failure_text(both_red))
h.test_result("failure_text is empty for a green run or a red with no names and no error lines",
              heal.failure_text(okr) == "" and heal.failure_text(CheckRun(**{**fr.__dict__, "trimmed": "boom\n"})) == "")


def _mk_check_log(name: str, head: bytes, filler: bytes, filler_count: int, tail: bytes) -> Path:
    """A check log: head, then filler repeated filler_count times, then tail."""
    p = TMP / "logs" / (name + ".log")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(head)
        for _ in range(filler_count):
            fh.write(filler)
        fh.write(tail)
    return p


def _red_run_on(log: Path) -> CheckRun:
    """A red run whose trimmed text names no dependency, so only the log can drive the classification."""
    return CheckRun(**{**fr.__dict__, "output_path": str(log), "trimmed": "FAIL tests/x.py::t1\n"})


MISSING = b"ModuleNotFoundError: No module named 'foo'\n"
line_1k = b"x" * 1023 + b"\n"
far_head = _mk_check_log("far-head", MISSING, line_1k, 300, b"FAIL tests/x.py::t1 - assert\n")
h.test_result("classify_check: a missing module far from the tail of a large log does not drive the classification",
              heal.classify_check(_red_run_on(far_head), None).cls == "check-work")
near_tail = _mk_check_log("near-tail", b"start\n", line_1k, 300, MISSING)
h.test_result("classify_check: a missing module in the tail of a large log is an environment failure",
              heal.classify_check(_red_run_on(near_tail), None).cls == "environment")
titles = _mk_check_log("titles", b"start\n", line_1k, 3,
                        "\u2713 infra marker alone (command not found): class is 'infra'\n"
                        "[Section 14] 'Cannot find module' pattern gives INCONCLUSIVE\n"
                        "\u2717 a real failing test\n".encode("utf-8"))
h.test_result("classify_check: a red whose passing tests only mention a missing tool is a work red (#625)",
              heal.classify_check(_red_run_on(titles), None).cls == "check-work")

# #939: a passing test whose name quotes a dependency error is not a missing dependency.
passing_name = _mk_check_log("passing-name", b"start\n", "\u2713 Cannot find module pattern gives INCONCLUSIVE\n".encode(), 3, b"AGGREGATE SUMMARY\nSuites failed: 1\n  \xe2\x9c\x97 test_real.py\n")
h.test_result("classify_check: a passing test named after a dependency error is a work failure (#939)",
              heal.classify_check(_red_run_on(passing_name), None).cls == "check-work")

# a check log over the 16 MB cap: only its last 16 MB is read, and invalid UTF-8 does not raise
invalid_filler = b"\xff\xfe" * (512 * 1024)  # 1 MB of undecodable bytes per copy
huge_head = _mk_check_log("huge-head", MISSING, invalid_filler, 18, b"FAIL tests/x.py::t1 - assert\n")
huge_ok = False
try:
    huge_cls = heal.classify_check(_red_run_on(huge_head), None).cls
    huge_ok = huge_cls == "check-work"
except Exception as exc:  # a raise here is the failure being tested for
    huge_cls = "raised %s: %s" % (type(exc).__name__, exc)
h.test_result("classify_check: a 18 MB log of invalid UTF-8 does not raise and ignores an early missing module",
              huge_ok, huge_cls)
huge_tail = _mk_check_log("huge-tail", b"start\n", invalid_filler, 18, MISSING)
h.test_result("classify_check: a huge log of invalid UTF-8 still finds a missing module in its tail",
              heal.classify_check(_red_run_on(huge_tail), None).cls == "environment")

# =============================================================================================
# check-flaky, check-work, reuse
# =============================================================================================

f1 = Box("flaky", confirm="true")
f1.results("fail", "pass")
run = heal.check(f1.ctx, "fast")
fl = f1.heals("check-flaky")
h.test_result("check-flaky: fails once then passes, continues; event names the test",
              run.ok and f1.runs() == 2 and len(fl) == 1 and "tests/test_a.py::test_one" in fl[0]["tests"][0], str(fl))

run = heal.check(f1.ctx, "fast")
h.test_result("check: a recorded pass on a clean tree is reused without running",
              run.ok and run.reused and f1.runs() == 2
              and any(e["kind"] == "check_reused" for e in f1.flow.events()))

def edit(box: Box, text: str) -> None:
    """What a fixer that changed something leaves behind: a new commit, so a new tree."""
    (box.clone / "fixed.txt").write_text(text)
    sh(["git", "add", "-A"], box.clone)
    sh(["git", "commit", "-q", "-m", "fix " + text.strip()], box.clone)


w1 = Box("work1", confirm="true")
w1.results("fail", "fail")
rounds: List[int] = []


def fixer_round1(run: CheckRun, rnd: int) -> None:
    rounds.append(rnd)
    edit(w1, "one\n")
    w1.results("pass")


run = heal.check(w1.ctx, "fast", fixer=fixer_round1)
h.test_result("check-work: fixer round 1 fixes", run.ok and rounds == [1] and w1.runs() == 3)

w2 = Box("work2", confirm="true")
w2.results("fail", "fail")
rounds2: List[int] = []


def fixer_round2(run: CheckRun, rnd: int) -> None:
    rounds2.append(rnd)
    edit(w2, "round %d\n" % rnd)
    w2.results("fail" if rnd == 1 else "pass")


run = heal.check(w2.ctx, "fast", fixer=fixer_round2)
h.test_result("check-work: round 2 fixes", run.ok and rounds2 == [1, 2] and w2.runs() == 4)

w3 = Box("work3", confirm="true")
w3.results("fail", "fail", "fail", "fail")
rounds3: List[int] = []
stop = expect_stop(lambda: heal.check(w3.ctx, "fast", fixer=lambda r, n: (rounds3.append(n), edit(w3, "r%d\n" % n))),
                   "check")
h.test_result("check-work: neither round fixes it stops `check` (two rounds, four runs)",
              stop is not None and rounds3 == [1, 2] and w3.runs() == 4 and stop.evidence is not None
              and any("fixer round 2" in t for t in stop.tried), str(stop))

w4 = Box("work4", confirm="true")
w4.results("fail", "fail", "fail", "fail")
red = heal.check(w4.ctx, "fast", fixer=lambda r, n: edit(w4, "r%d\n" % n), raise_on_fail=False)
h.test_result("check-work: raise_on_fail=False returns the red run", not red.ok and w4.runs() == 4)

w5 = Box("work5", confirm="true")
w5.results("fail", "fail")
stop = expect_stop(lambda: heal.check(w5.ctx, "fast"), "check")
h.test_result("check-work: no fixer stops `check`", stop is not None and w5.runs() == 2, str(stop))

# =============================================================================================
# A tree is measured once per command (#571)
# =============================================================================================


def journal_of(box: Box) -> str:
    p = box.flow.path / "journal.md"
    return p.read_text() if p.is_file() else ""


def without_confirm(box: Box) -> Any:
    return dataclasses.replace(box.ctx, cfg=dataclasses.replace(box.ctx.cfg, check_confirm_red=False))


r1 = Box("reuse1", confirm="true")
r1.results("fail", "fail", "fail", "fail")
idle: List[int] = []
stop = expect_stop(lambda: heal.check(r1.ctx, "fast", fixer=lambda r, n: idle.append(n)), "check")
r1_tree = sh(["git", "rev-parse", "HEAD^{tree}"], r1.clone)
h.test_result("reuse: fixer rounds that change nothing do not re-run the check (two runs, not four)",
              stop is not None and idle == [1, 2] and r1.runs() == 2, "runs=%d" % r1.runs())
h.test_result("reuse: the journal records each reuse with the tree it was keyed on",
              journal_of(r1).count("not re-run: tree %s already failed" % r1_tree[:12]) == 2, journal_of(r1))
h.test_result("reuse: each reuse is an event carrying the full tree",
              [e.get("tree") for e in r1.flow.events() if e["kind"] == "check_reused"] == [r1_tree, r1_tree])

red = heal.check(r1.ctx, "fast", raise_on_fail=False)
h.test_result("reuse: a later check of the same red tree runs nothing", not red.ok and red.reused and r1.runs() == 2)

edit(r1, "moved\n")
r1.results("pass")
run = heal.check(r1.ctx, "fast")
h.test_result("reuse: a new tree is measured", run.ok and not run.reused and r1.runs() == 3)

r2 = Box("reuse2")
r2.results("fail", "pass")
red = heal.check(without_confirm(r2), "fast", raise_on_fail=False)
h.test_result("confirm_red off: a red is not re-run to look for a flake", not red.ok and r2.runs() == 1)

r3 = Box("reuse3", confirm="true")
r3.results("fail", "fail", "pass")
heal.check(r3.ctx, "fast", raise_on_fail=False)
checks.clear_reds(r3.flow.path)
run = heal.check(r3.ctx, "fast")
h.test_result("reuse: clearing the reds (resume, install) measures the same tree again",
              run.ok and not run.reused and r3.runs() == 3)

r4 = Box("reuse4")
r4.results("fail", "fail")
other = FlowDir.create("reuse4-other", 2, "Other flow", r4.clone)
other.set("worktree", str(r4.clone))
other.set("base", "main")
heal.check(r4.ctx, "fast", raise_on_fail=False)
h.test_result("reuse: a red belongs to its flow, never to another flow on the same repo",
              checks.red_before(r4.flow.path, sh(["git", "rev-parse", "HEAD^{tree}"], r4.clone),
                                r4.ctx.cfg.check_fast) is not None
              and checks.red_before(other.path, sh(["git", "rev-parse", "HEAD^{tree}"], r4.clone),
                                    r4.ctx.cfg.check_fast) is None)

# A full pass on a tree also satisfies the fast check on that tree; nothing else is widened (#983).


def split_checks(box: Box) -> Any:
    """The box's context with a full check command distinct from the fast one (both run the scripted check)."""
    return dataclasses.replace(box.ctx, cfg=dataclasses.replace(
        box.ctx.cfg, check_full=box.ctx.cfg.check_fast + " full", check_confirm_red=False))


s1 = Box("strength1")
s1_ctx = split_checks(s1)
s1.results("pass")
heal.check(s1_ctx, "full")
run = heal.check(s1_ctx, "fast")
s1_reuse = [e for e in s1.flow.events() if e["kind"] == "check_reused"]
h.test_result("reuse by strength: a full pass on a clean tree satisfies the fast check without running it",
              run.ok and run.reused and s1.runs() == 1 and run.command == s1_ctx.cfg.check_fast
              and [e.get("command") for e in s1_reuse] == [s1_ctx.cfg.check_full]
              and "already passed `%s`" % s1_ctx.cfg.check_full in journal_of(s1),
              "runs=%d reuse=%r" % (s1.runs(), s1_reuse))

s2 = Box("strength2")
s2_ctx = split_checks(s2)
s2.results("pass", "pass")
heal.check(s2_ctx, "fast")
run = heal.check(s2_ctx, "full")
h.test_result("reuse by strength: a fast pass never satisfies the full check",
              run.ok and not run.reused and s2.runs() == 2, "runs=%d" % s2.runs())

s3 = Box("strength3")
s3_ctx = split_checks(s3)
s3.results("pass", "pass")
heal.check(s3_ctx, "full")
(s3.clone / "README.md").write_text("edited, not committed\n")
run = heal.check(s3_ctx, "fast")
h.test_result("reuse by strength: a dirty worktree runs the fast check even after a full pass",
              run.ok and not run.reused and s3.runs() == 2, "runs=%d" % s3.runs())

s4 = Box("strength4")
s4_ctx = split_checks(s4)
s4.results("fail", "pass")
heal.check(s4_ctx, "full", raise_on_fail=False)
run = heal.check(s4_ctx, "fast")
h.test_result("reuse by strength: a recorded full red does not make the fast check red",
              run.ok and not run.reused and s4.runs() == 2, "runs=%d ok=%s" % (s4.runs(), run.ok))

# =============================================================================================
# A fixer that says it cannot fix from here (#572)
# =============================================================================================


def blocked(needs: str, what: str, reason: str) -> Dict[str, Any]:
    return {"status": "blocked", "summary": "could not", "blocked": {"reason": reason, "needs": needs, "what": what}}


k1 = Box("blocked1", confirm="true")
k1.results("fail", "fail")
k1.script([{"role": "fixer", "output": blocked("shell", "git merge origin/main",
                                                 "The branch is behind the base and I have no shell.")}],
          default={"output": DONE})
caught: List[FlowStop] = []
try:
    heal.check(k1.ctx, "fast", fixer=work.check_fixer(k1.ctx, ["a.py"]))
except FlowStop as exc:
    caught.append(exc)
    STOPS.append(exc)
k1s = caught[0] if caught else None
h.test_result("blocked: one fixer launch, no retry on a stronger model, no second round",
              len(k1.launches()) == 1 and k1.runs() == 2, "%d launches" % len(k1.launches()))
h.test_result("blocked: the stop is `implement`, names the plan as the cause and re-planning as the fix",
              isinstance(k1s, heal.Blocked) and k1s.cls == "implement" and "re-plan" in k1s.reason
              and "environment" not in k1s.reason
              and "git merge origin/main" in k1s.reason
              and "The branch is behind the base and I have no shell." in k1s.reason, str(k1s))
h.test_result("blocked: recorded as a heal event and in the journal, not as a shortfall",
              len(k1.heals("blocked")) == 1 and k1.heals("blocked")[0]["needs"] == "shell"
              and not k1.heals("unit-shortfall") and "not retried on a stronger model" in journal_of(k1))
shell_row = heal.BLOCKED_NEEDS["shell"]
h.test_result("blocked: the shell need maps to an implement stop via a three-element tuple with a fix sentence",
              len(shell_row) == 3 and shell_row[0] == "implement" and "re-plan" in shell_row[2]
              and heal.BLOCKED_NEEDS["environment"][0] == "environment" and heal.BLOCKED_NEEDS["human"][0] == "human",
              str(shell_row))

k2 = Box("blocked2", install=True, confirm="true")
k2.results("fail", "fail", "pass")
k2.script([{"role": "fixer", "output": blocked("environment", "the pytest plugin", "A plugin is not installed.")}],
          default={"output": DONE})
run = heal.check(k2.ctx, "fast", fixer=work.check_fixer(k2.ctx, ["a.py"]))
h.test_result("blocked: an environment need runs the install once and re-checks (the allowed heal)",
              run.ok and k2.installs() == 1 and len(k2.launches()) == 1 and k2.runs() == 3)

k3 = Box("blocked3")
k3.results("fail", "fail")
k3.script([{"role": "fixer", "output": blocked("environment", "node 20", "The tool is too old.")}],
          default={"output": DONE})
stop = expect_stop(lambda: heal.check(k3.ctx, "fast", fixer=work.check_fixer(k3.ctx, ["a.py"])), "environment")
h.test_result("blocked: an environment need with no install command stops, naming it",
              stop is not None and "node 20" in stop.reason and len(k3.launches()) == 1, str(stop))

k4 = Box("blocked4")
k4.script([{"output": dict(blocked("other_file", "src/other.py", "The bug is in a file I may not edit."),
                           ), "write_files": {"a.py": "x = 2\n"}}])
stop = expect_stop(lambda: heal.write_call(k4.ctx, work_spec(k4), ["a.py"], [], "unit 1"), "implement")
h.test_result("blocked: an implementer is not retried either, and work inside its bounds is kept",
              isinstance(stop, heal.Blocked) and stop.needs == "other_file" and stop.what == "src/other.py"
              and len(k4.launches()) == 1 and any("(partial)" in x for x in k4.log_subjects()), str(stop))

k5 = Box("blocked5")
k5.script([{"output": {"status": "blocked", "summary": "Needs a product call."}}])
stop = expect_stop(lambda: heal.write_call(k5.ctx, work_spec(k5), ["a.py"], [], "unit 1"), "human")
h.test_result("blocked: with no detail it is a human need quoting the summary",
              stop is not None and "Needs a product call." in stop.reason, str(stop))

# =============================================================================================
# base-stale
# =============================================================================================


def behind_box(name: str, own: Dict[str, str], upstream: Dict[str, str], install: bool = False,
               confirm: Optional[str] = None) -> Box:
    b = Box(name, files={"shared.txt": "base\n"}, install=install, confirm=confirm)
    sh(["git", "checkout", "-q", "-b", "flow/x"], b.clone)
    for rel, text in own.items():
        (b.clone / rel).write_text(text)
    sh(["git", "add", "-A"], b.clone)
    sh(["git", "commit", "-q", "-m", "own work"], b.clone)
    other = TMP / (name + "-other")
    sh(["git", "clone", "-q", str(b.origin), str(other)], TMP)
    sh(["git", "config", "user.name", "o"], other)
    sh(["git", "config", "user.email", "o@example.invalid"], other)
    for rel, text in upstream.items():
        (other / rel).write_text(text)
    sh(["git", "add", "-A"], other)
    sh(["git", "commit", "-q", "-m", "upstream work"], other)
    sh(["git", "push", "-q", "origin", "main"], other)
    return b


s0 = Box("notbehind")
h.test_result("base-stale: not behind returns False", heal.sync_base(s0.ctx) is False)

s1 = behind_box("sb1", {"mine.txt": "m\n"}, {"theirs.txt": "t\n"})
s1.script([])
h.test_result("base-stale: behind and clean merges, True, no model call",
              heal.sync_base(s1.ctx) is True and (s1.clone / "theirs.txt").exists()
              and len(s1.launches()) == 0 and len(s1.heals("base-stale")) == 1)

s1c = behind_box("sb1c", {"mine.txt": "m\n"}, {"theirs.txt": "t\n"})
s1c.script([])
s1c.results("fail", "pass")
run = heal.check(s1c.ctx, "fast")
h.test_result("base-stale: a red check on a branch behind the base merges the base before any fixer",
              run.ok and (s1c.clone / "theirs.txt").exists() and s1c.runs() == 2
              and len(s1c.launches()) == 0 and len(s1c.heals("base-stale")) == 1)

# #939: the base merge brings in a new dependency; the red after it is healed by the install, not a fixer.
s1d = behind_box("sb1d", {"mine.txt": "m\n"}, {"theirs.txt": "t\n"}, install=True)
s1d.script([])
s1d.results("fail", "dep", "pass")
run = heal.check(s1d.ctx, "fast", fixer=lambda r, n: (_ for _ in ()).throw(AssertionError("fixer called")))
h.test_result("base-stale: a missing dependency after the base merge runs the install, with no fixer (#939)",
              run.ok and s1d.installs() == 1 and s1d.runs() == 3 and len(s1d.launches()) == 0,
              "%s installs=%d runs=%d" % (run.ok, s1d.installs(), s1d.runs()))

s2 = behind_box("sb2", {"shared.txt": "mine\n"}, {"shared.txt": "theirs\n"})
s2.script([{"role": "conflict_resolver", "write_files": {"shared.txt": "mine and theirs\n"}, "output": DONE}])
ok = heal.sync_base(s2.ctx)
parents = sh(["git", "log", "-1", "--format=%p"], s2.clone).split()
h.test_result("base-stale: conflict resolved by the resolver, merged and checked",
              ok is True and (s2.clone / "shared.txt").read_text() == "mine and theirs\n"
              and len(s2.launches()) == 1 and s2.runs() == 1 and len(parents) == 2
              and gitops.changed_files(s2.clone) == [], str(s2.launches()))
h.test_result("base-stale: resolver ran as a writer with edit tools only",
              "Edit" in s2.launches()[0]["argv"][s2.launches()[0]["argv"].index("--tools") + 1])

s3 = behind_box("sb3", {"shared.txt": "mine\n"}, {"shared.txt": "theirs\n"})
pre = s3.head()
s3.script([{"role": "conflict_resolver", "output": DONE}])
stop = expect_stop(lambda: heal.sync_base(s3.ctx), "conflict")
h.test_result("base-stale: unresolved conflict stops `conflict`, worktree clean on the old head",
              stop is not None and "shared.txt" in stop.reason and s3.head() == pre
              and gitops.changed_files(s3.clone) == [] and len(s3.launches()) == 1
              and not (s3.clone / ".git" / "MERGE_HEAD").exists(), str(stop))

s4 = behind_box("sb4", {"shared.txt": "mine\n"}, {"shared.txt": "theirs\n"})
pre = s4.head()
s4.results("fail", "fail")
s4.script([{"role": "conflict_resolver", "write_files": {"shared.txt": "both\n"}, "output": DONE}])
stop = expect_stop(lambda: heal.sync_base(s4.ctx), "conflict")
h.test_result("base-stale: resolved but the check is red stops `conflict` and restores the old head",
              stop is not None and s4.head() == pre and gitops.changed_files(s4.clone) == []
              and stop.evidence is not None and "check" in stop.reason, str(stop))

# #776: the branch's own red plus a conflicting base: the merge is kept and the fixer still runs.
s5 = behind_box("sb5", {"shared.txt": "mine\n"}, {"shared.txt": "theirs\n"}, confirm="true")
s5.results("fail", "fail", "fail", "fail", "pass")
s5.script([{"role": "conflict_resolver", "write_files": {"shared.txt": "both\n"}, "output": DONE}])
fixed: List[int] = []


def _fix776(_run: CheckRun, rnd: int) -> None:
    fixed.append(rnd)
    (s5.clone / "fix.txt").write_text("fixed\n")
    sh(["git", "add", "-A"], s5.clone)
    sh(["git", "commit", "-q", "-m", "fix"], s5.clone)


try:
    run776: Optional[CheckRun] = heal.check(s5.ctx, "fast", fixer=_fix776)
    err776 = ""
except FlowStop as exc:
    run776, err776 = None, "%s: %s" % (exc.cls, exc.reason)
h.test_result("#776: a red that predates a conflicting base merge still reaches the fixer, with no conflict stop",
              run776 is not None and run776.ok and fixed == [1] and (s5.clone / "shared.txt").read_text() == "both\n",
              err776 or str(fixed))

# =============================================================================================
# unit-shortfall and protected (write_call)
# =============================================================================================

u1 = Box("short1", files={"src/keep.py": "k\n"})
partial_files = {"src/a.py": "partial\n"}
u1.script([{"mode": "max_turns", "write_files": partial_files},
           {"write_files": {"src/b.py": "rest\n"}, "output": DONE}])
r = heal.write_call(u1.ctx, work_spec(u1), ["src/"], [], "unit 1")
lines = u1.launches()
subjects = u1.log_subjects()
h.test_result("unit-shortfall: max turns with progress continues on the same model, succeeds",
              r.ok and len(lines) == 2 and lines[0]["model"] == "haiku" and lines[1]["model"] == "haiku"
              and lines[1]["resume"] is None and "already committed" in lines[1]["prompt"]
              and "implement the unit" in lines[1]["prompt"]
              and subjects[:2] == ["unit 1", "unit 1 (partial)"] and gitops.changed_files(u1.clone) == []
              and (u1.clone / "src" / "a.py").exists(), "%s %s" % (subjects, [x["model"] for x in lines]))

# Two progress continuations on haiku, then a no-progress attempt escalates to sonnet, which also
# reaches max turns with no progress and stops `implement`.
u2 = Box("short2")
u2.script([{"mode": "max_turns", "write_files": {"src/a.py": "p1\n"}},
           {"mode": "max_turns", "write_files": {"src/b.py": "p2\n"}},
           {"mode": "max_turns"},
           {"mode": "max_turns"}])
stop = expect_stop(lambda: heal.write_call(u2.ctx, work_spec(u2), ["src/"], [], "unit 2"), "implement")
u2_lines = u2.launches()
h.test_result("unit-shortfall: progress continues on the same model, no-progress attempt escalates, then stops `implement`",
              stop is not None and [x["model"] for x in u2_lines] == ["haiku", "haiku", "haiku", "sonnet"]
              and u2.log_subjects()[:2] == ["unit 2 (partial)", "unit 2 (partial)"]
              and gitops.changed_files(u2.clone) == [], str(stop))

u3 = Box("short3")
u3.script([{"output": {"status": "partial", "summary": "half", "remaining": ["finish the parser"]},
            "write_files": {"src/a.py": "half\n"}},
           {"output": DONE, "write_files": {"src/b.py": "done\n"}}])
r = heal.write_call(u3.ctx, work_spec(u3), ["src/"], [], "unit 3")
lines = u3.launches()
h.test_result("unit-shortfall: status partial retries once on the stronger model with what remains",
              r.ok and len(lines) == 2 and lines[1]["model"] == "sonnet" and "finish the parser" in lines[1]["prompt"]
              and u3.log_subjects()[:2] == ["unit 3", "unit 3 (partial)"])

u3n = Box("short3n")  # out of bounds, then partial: the stronger model starts fresh, so it needs the rule again
u3n.script([{"output": DONE, "write_files": {"other/x.py": "x\n"}},
            {"output": {"status": "partial", "summary": "half"}, "write_files": {"src/a.py": "half\n"}},
            {"output": DONE, "write_files": {"src/b.py": "done\n"}}])
r = heal.write_call(u3n.ctx, work_spec(u3n), ["src/"], [], "unit 3n")
lines = u3n.launches()
h.test_result("unit-shortfall: an escalated retry keeps the rule note from the reverted attempt",
              r.ok and [x["model"] for x in lines] == ["haiku", "haiku", "sonnet"] and lines[2]["resume"] is None
              and "These changes were reverted" in lines[2]["prompt"] and "other/x.py" in lines[2]["prompt"], str(lines))

u3b = Box("short3b")
u3b.script([{"output": {"status": "partial", "summary": "half"}}, {"output": {"status": "partial", "summary": "h"}}])
stop = expect_stop(lambda: heal.write_call(u3b.ctx, work_spec(u3b), [], [], "unit"), "implement")
h.test_result("unit-shortfall: status partial twice stops `implement`", stop is not None and len(u3b.launches()) == 2)

n1 = Box("needs")
n1.script([{"output": {"status": "needs_answers", "summary": "s",
                       "questions": []}, "write_files": {"src/a.py": "v\n"}}])
r = heal.write_call(n1.ctx, work_spec(n1), [], [], "unit n")
h.test_result("write_call: needs_answers is returned as-is, valid work committed",
              r.output is not None and r.output["status"] == "needs_answers" and len(n1.launches()) == 1
              and n1.log_subjects()[0] == "unit n")

f1 = Box("fmt1", fmt="for f in src/*.py; do tr a-z A-Z < $f > $f.t && mv $f.t $f; done")
f1.script([{"write_files": {"src/a.py": "lower\n"}, "output": DONE}])
heal.write_call(f1.ctx, work_spec(f1), ["src/"], [], "unit f")
h.test_result("commit: the repo's format command runs before the driver commits",
              sh(["git", "show", "HEAD:src/a.py"], f1.clone) == "LOWER"
              and gitops.changed_files(f1.clone) == []
              and any(e["kind"] == "format" and e.get("ok") for e in f1.flow.events()), str(f1.flow.events()))

f2 = Box("fmt2", fmt="exit 3")
f2.script([{"write_files": {"src/a.py": "kept\n"}, "output": DONE}])
heal.write_call(f2.ctx, work_spec(f2), ["src/"], [], "unit f2")
h.test_result("commit: a failing format command is recorded and the commit still happens",
              f2.log_subjects()[0] == "unit f2"
              and any(e["kind"] == "format" and not e.get("ok") for e in f2.flow.events()))

def reject_hook(box: Box) -> None:
    hook = box.clone / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\necho hook says no >&2\nexit 1\n")
    hook.chmod(0o755)


k1 = Box("hook1")
reject_hook(k1)
k1.script([{"write_files": {"src/a.py": "x\n"}, "output": DONE}])
try:
    heal.write_call(k1.ctx, work_spec(k1), ["src/"], [], "unit k1")
    rejected = False
except gitops.GitError as exc:
    rejected = "hook says no" in str(exc)
h.test_result("commit: by default a rejecting commit hook is honoured", rejected)

k2 = Box("hook2", hooks=False)
reject_hook(k2)
k2.script([{"write_files": {"src/a.py": "x\n"}, "output": DONE}])
heal.write_call(k2.ctx, work_spec(k2), ["src/"], [], "unit k2")
h.test_result("commit: commit_hooks false skips the repo's commit hook",
              k2.log_subjects()[0] == "unit k2" and gitops.changed_files(k2.clone) == [])

p1 = Box("prot1", files={"locked/secret.txt": "orig\n"}, protected=["locked/"])
p1.script([{"write_files": {"src/a.py": "x\n", "locked/secret.txt": "hacked\n"}, "output": DONE,
            "session_id": "S-p"},
           {"write_files": {"src/a.py": "x2\n"}, "output": DONE, "session_id": "S-p"}])
r = heal.write_call(p1.ctx, work_spec(p1), ["src/"], ["locked/"], "unit p")
lines = p1.launches()
h.test_result("protected: touched protected file is reverted, retried with the rule restated, succeeds",
              r.ok and len(lines) == 2 and lines[1]["resume"] == "S-p" and "locked/secret.txt" in lines[1]["prompt"]
              and (p1.clone / "locked" / "secret.txt").read_text() == "orig\n"
              and p1.log_subjects()[0] == "unit p" and len(p1.heals("protected")) == 1)

p2 = Box("prot2", files={"locked/secret.txt": "orig\n"}, protected=["locked/"])
p2.script([], default={"write_files": {"locked/secret.txt": "hacked\n"}, "output": DONE})
stop = expect_stop(lambda: heal.write_call(p2.ctx, work_spec(p2), [], ["locked/"], "unit p"), "protected")
h.test_result("protected: twice stops `protected`, naming the path, file unchanged",
              stop is not None and "locked/secret.txt" in stop.reason and len(p2.launches()) == 2
              and (p2.clone / "locked" / "secret.txt").read_text() == "orig\n"
              and gitops.changed_files(p2.clone) == [], str(stop))

p3 = Box("prot3")
p3.script([{"write_files": {"src/a.py": "x\n", "docs/outside.md": "o\n"}, "output": DONE},
           {"write_files": {"src/a.py": "x\n"}, "output": DONE}])
r = heal.write_call(p3.ctx, work_spec(p3), ["src/"], [], "unit o")
h.test_result("protected: a file outside `allowed` counts and is removed",
              r.ok and not (p3.clone / "docs" / "outside.md").exists() and len(p3.launches()) == 2
              and (p3.clone / "src" / "a.py").exists())

# The stop wording names the last model, and an existing file this unit edited is progress, not "already written".
w1 = Box("short4")
w1.script([{"mode": "max_turns", "write_files": {"src/a.py": "p1\n"}},
           {"mode": "max_turns", "write_files": {"src/b.py": "p2\n"}},
           {"mode": "max_turns", "write_files": {"src/c.py": "p3\n"}},
           {"mode": "max_turns", "write_files": {"src/d.py": "p4\n"}}])
stop = expect_stop(lambda: heal.write_call(w1.ctx, work_spec(w1), ["src/"], [], "unit 4"), "implement")
h.test_result("unit-shortfall: progress on every launch names the count and the last model",
              isinstance(stop, heal.UnitUnfinished) and len(w1.launches()) == 4
              and "ran out of turns 4 times (last attempt on haiku)" in stop.reason, str(stop))

e1 = Box("edit-exist", files={"src/a.py": "a\n", "src/b.py": "b\n"})
e1_since = e1.head()
e1.script([{"mode": "max_turns", "write_files": {"src/a.py": "p1\n"}},
           {"mode": "max_turns", "write_files": {"src/a.py": "p2\n"}},
           {"mode": "max_turns", "write_files": {"src/a.py": "p3\n"}},
           {"mode": "max_turns", "write_files": {"src/a.py": "p4\n"}}])
stop = expect_stop(lambda: heal.write_call(e1.ctx, work_spec(e1), ["src/a.py", "src/b.py"], [], "unit e1"),
                   "implement")
e1_lines = e1.launches()
h.test_result("unit-shortfall: an existing file the unit edited is written, the untouched one is still missing",
              isinstance(stop, heal.UnitUnfinished) and stop.remaining == ["src/b.py"]
              and "1 of 2 files written" in stop.reason and len(e1_lines) == 4
              and "Already written: src/a.py." in e1_lines[1]["prompt"]
              and "Still missing: src/b.py." in e1_lines[1]["prompt"], str(stop))
h.test_result("unit-shortfall: a directory unit's remaining says what is unknown, never empty",
              heal._remaining_for(e1.clone, ["src/"], e1_since, res())[0].startswith(heal.UNKNOWN_REMAINING))

# A protected-path retry after a continuation (no session id) keeps the continuation note.
pr = Box("prot-cont", files={"locked/secret.txt": "orig\n"}, protected=["locked/"])
pr.script([{"mode": "max_turns", "write_files": {"src/a.py": "p1\n"}},
           {"write_files": {"locked/secret.txt": "hacked\n", "src/b.py": "x\n"}, "output": DONE, "session_id": ""},
           {"write_files": {"src/b.py": "x\n"}, "output": DONE, "session_id": ""}])
r = heal.write_call(pr.ctx, work_spec(pr), ["src/"], ["locked/"], "unit pr")
pr_lines = pr.launches()
h.test_result("protected retry after a continuation keeps the continuation note and the task",
              r.ok and len(pr_lines) == 3 and pr_lines[2]["resume"] is None
              and "already committed" in pr_lines[2]["prompt"] and "implement the unit" in pr_lines[2]["prompt"]
              and "locked/secret.txt" in pr_lines[2]["prompt"]
              and (pr.clone / "locked" / "secret.txt").read_text() == "orig\n", str([x["prompt"][-160:] for x in pr_lines]))

# =============================================================================================
# cleanup
# =============================================================================================

c1 = Box("clean")
attempts = {"n": 0}


def flaky_cleanup() -> None:
    attempts["n"] += 1
    if attempts["n"] < 2:
        raise RuntimeError("worktree busy")


warn = heal.after_merge(c1.ctx, "worktree removal", flaky_cleanup)
h.test_result("cleanup: fails once, retried, no warning", warn is None and attempts["n"] == 2)

attempts["n"] = 0


def broken_cleanup() -> None:
    attempts["n"] += 1
    raise RuntimeError("still busy")


try:
    warn = heal.after_merge(c1.ctx, "worktree removal", broken_cleanup)
    raised = False
except Exception:
    warn = None
    raised = True
h.test_result("cleanup: fails twice gives a warning string and never raises",
              not raised and warn is not None and "still busy" in warn and attempts["n"] == 2
              and any(e.get("cls") == "cleanup" for e in c1.flow.events() if e["kind"] == "heal"), str(warn))
h.test_result("cleanup: success first time is None with no retry",
              heal.after_merge(c1.ctx, "x", lambda: None) is None)

# =============================================================================================
# F12: reused_red_base_moved - verify sync_base happens when base moves with tree unchanged
# =============================================================================================

rb1 = Box("reused_red_base_moved", files={"shared.txt": "base\n"}, confirm="true")
sh(["git", "checkout", "-q", "-b", "flow/x"], rb1.clone)
(rb1.clone / "mine.txt").write_text("m\n")
sh(["git", "add", "-A"], rb1.clone)
sh(["git", "commit", "-q", "-m", "own work"], rb1.clone)
rb1.script([])
rb1.results("fail", "fail", "pass")
heal.check(rb1.ctx, "fast", raise_on_fail=False)  # records the red against this tree (base not yet moved)
other1 = TMP / "reused_red_base_moved-other2"
sh(["git", "clone", "-q", str(rb1.origin), str(other1)], TMP)
sh(["git", "config", "user.name", "o"], other1)
sh(["git", "config", "user.email", "o@example.invalid"], other1)
(other1 / "theirs.txt").write_text("t\n")
sh(["git", "add", "-A"], other1)
sh(["git", "commit", "-q", "-m", "base moved"], other1)
sh(["git", "push", "-q", "origin", "main"], other1)  # base moves; the branch's tree is unchanged
fixer_calls: List[int] = []
run_moved = heal.check(rb1.ctx, "fast", fixer=lambda r, n: fixer_calls.append(n), raise_on_fail=False)
h.test_result("reused_red_base_moved: the base is merged in before a reused red reaches a fixer",
              run_moved.ok and (rb1.clone / "theirs.txt").exists() and not fixer_calls,
              "ok=%s theirs=%s fixer=%s" % (run_moved.ok, (rb1.clone / "theirs.txt").exists(), fixer_calls))

# =============================================================================================
# F14: Blocked-needs vocabulary equality test
# =============================================================================================

h.test_result("F14: heal.BLOCKED_NEEDS keys match schemas.BLOCKED_NEEDS",
              set(heal.BLOCKED_NEEDS.keys()) == set(schemas.BLOCKED_NEEDS),
              f"heal keys {set(heal.BLOCKED_NEEDS.keys())} != schemas {set(schemas.BLOCKED_NEEDS)}")

# =============================================================================================
# F13: Unreadable red output treated as absent (run fresh)
# =============================================================================================

rb2 = Box("reused_red_unreadable_output")
rb2.results("fail", "fail")
red_first = heal.check(rb2.ctx, "fast", raise_on_fail=False)  # records a red with an output file
Path(red_first.output_path).unlink()  # the recorded output can no longer be read
rb2.results("pass")
rb2_fixer: List[int] = []
run_after_unreadable = heal.check(rb2.ctx, "fast", fixer=lambda r, n: rb2_fixer.append(n), raise_on_fail=False)
h.test_result("F13: unreadable red output is treated as absent, check runs fresh",
              run_after_unreadable.ok and not run_after_unreadable.reused and not rb2_fixer,
              "ok=%s reused=%s fixer=%s" % (run_after_unreadable.ok, run_after_unreadable.reused, rb2_fixer))

# =============================================================================================
# No stop without a reason
# =============================================================================================

h.test_result("every stop raised in this suite has a class, a reason, and (where healed) tried",
              len(STOPS) >= 15 and all(s.cls and s.reason.strip() for s in STOPS), str(len(STOPS)))
h.test_result("every heal stop carries a stop class from the table",
              all(s.cls in ("limit", "runner", "environment", "conflict", "check", "implement", "permission",
                            "protected", "budget", "human") for s in STOPS))
h.test_result("every heal event is a heal with a cls and an action",
              all("cls" in e and "action" in e for b in (box, e1, w3, s2, u1, p1)
                  for e in b.flow.events() if e["kind"] == "heal"))

# -- round 2 (spec-blind author): F3 an unplanned missing module is a dependency and reaches the install heal
f3 = Box("f3-dep-install", install=True, files={"src/__init__.py": ""})
f3.flow.set("protected", ["tests/test_new.py"])
f3.results("specdep", "pass")
run_f3 = heal.check(f3.ctx, "fast")
h.test_result("F3: a missing dependency that no unit plans runs the install heal once and re-checks green",
              run_f3.ok and f3.installs() == 1 and f3.runs() == 2,
              "ok=%s installs=%d runs=%d" % (run_f3.ok, f3.installs(), f3.runs()))


# -- round 3: run_once honours check.confirm_red
ro1 = Box("runonce-confirm-off")
ro1.results("fail", "pass")
ro_run = heal.run_once(without_confirm(ro1), "fast", ro1.ctx.cfg.check_fast)
h.test_result("round 3: run_once with confirm_red off runs the command once and returns the red",
              not ro_run.ok and ro1.runs() == 1, "runs=%d" % ro1.runs())
ro2 = Box("runonce-confirm-on", confirm="true")
ro2.results("fail", "pass")
ro_run2 = heal.run_once(ro2.ctx, "fast", ro2.ctx.cfg.check_fast)
h.test_result("round 3: run_once with confirm_red on re-runs a red once", ro_run2.ok and ro2.runs() == 2,
              "runs=%d" % ro2.runs())

# -- #983: check.confirm_red auto (the default) skips the re-run only for a red that names its failures
an = Box("auto-named")
an.results("fail", "pass")
runs_at_fix: List[int] = []


def _fix_named(_run: CheckRun, rnd: int) -> None:
    runs_at_fix.append(an.runs())
    edit(an, "named %d\n" % rnd)


an_run = heal.check(an.ctx, "fast", fixer=_fix_named)
skipped = [e for e in an.flow.events() if e.get("confirm") == "skipped-named"]
h.test_result("confirm_red auto: a red naming a failing test goes to the fixer after one run, and the skip is recorded",
              an.ctx.cfg.check_confirm_red == "auto" and an_run.ok and runs_at_fix == [1] and an.runs() == 2
              and len(skipped) == 1 and skipped[0]["kind"] == "heal" and not an.heals("check-flaky")
              and "no confirm re-run" in journal_of(an), "runs_at_fix=%s runs=%d skipped=%s" % (runs_at_fix, an.runs(), skipped))

au = Box("auto-unnamed")
au.results("crash", "pass")
au_fixes: List[int] = []
au_run = heal.check(au.ctx, "fast", fixer=lambda r, n: au_fixes.append(n))
h.test_result("confirm_red auto: a red that names nothing is re-run once, and a pass there is a flake",
              au_run.ok and au.runs() == 2 and not au_fixes and len(au.heals("check-flaky")) == 1
              and not [e for e in au.flow.events() if e.get("confirm") == "skipped-named"],
              "runs=%d fixes=%s" % (au.runs(), au_fixes))

ra = Box("runonce-auto")
ra.results("fail", "pass")
ra_run = heal.run_once(ra.ctx, "fast", ra.ctx.cfg.check_fast)
h.test_result("confirm_red auto: run_once returns a named red with no re-run", not ra_run.ok and ra.runs() == 1,
              "runs=%d" % ra.runs())


# -- #1004: a fixer round that changes nothing re-runs the check once, so a flaky named red is tried again
ia = Box("idle-pass", confirm="false")
ia.results("fail", "pass")
ia_rounds: List[int] = []
ia_run = heal.check(ia.ctx, "fast", fixer=lambda r, n: ia_rounds.append(n))
ia_fl = ia.heals("check-flaky")
h.test_result("idle fixer: the tree is unchanged, the re-run passes, the flow continues with one check-flaky heal",
              ia_run.ok and not ia_run.reused and ia_rounds == [1] and ia.runs() == 2 and len(ia_fl) == 1
              and "changed nothing" in ia_fl[0]["action"] and "tests/test_a.py::test_one" in ia_fl[0]["tests"][0],
              "runs=%d rounds=%s heals=%s" % (ia.runs(), ia_rounds, ia_fl))

ib = Box("idle-fail")
ib.results("fail", "fail", "pass")
ib_rounds: List[int] = []
ib_red = heal.check(ib.ctx, "fast", fixer=lambda r, n: ib_rounds.append(n), raise_on_fail=False)
h.test_result("idle fixer: the re-run fails, round 2 runs, and the same tree is not run a third time",
              not ib_red.ok and ib_red.reused and ib_rounds == [1, 2] and ib.runs() == 2
              and not ib.heals("check-flaky"), "runs=%d rounds=%s" % (ib.runs(), ib_rounds))

ic = Box("idle-moved", confirm="false")
ic.results("fail", "fail", "pass")
ic_rounds: List[int] = []


def _fix_moved(_run: CheckRun, rnd: int) -> None:
    ic_rounds.append(rnd)
    edit(ic, "moved %d\n" % rnd)


ic_run = heal.check(ic.ctx, "fast", fixer=_fix_moved)
h.test_result("idle fixer: a fixer that commits a change is measured as before, with no flaky re-run",
              ic_run.ok and ic_rounds == [1, 2] and ic.runs() == 3 and not ic.heals("check-flaky")
              and len([e for e in ic.heals("check-work") if "check green after fixer round 2" in e.get("action", "")]) == 1,
              "runs=%d rounds=%s" % (ic.runs(), ic_rounds))

# -- driver-owned command changes: check reverts with a saved copy, install commits, F19 ----------
# A check that writes a tracked and an untracked file: both are reverted and a copy of each is saved.
cw = Box("check-writes")
cw_run = heal._run_check(cw.ctx, "fast", "echo changed >> README.md && echo new > newfile.txt && exit 1")
cw_saved = cw.heals("driver-changes")[-1]["saved"] if cw.heals("driver-changes") else ""
h.test_result("check changes: a tracked and an untracked file written by a check are both reverted",
              gitops.changed_files(cw.clone) == [] and (cw.clone / "README.md").read_text() == "hi\n"
              and not (cw.clone / "newfile.txt").exists(), repr(gitops.changed_files(cw.clone)))
h.test_result("check changes: the reverted tracked change and the untracked copy are saved",
              bool(cw_saved) and "changed" in (Path(cw_saved) / "tracked.patch").read_text()
              and (Path(cw_saved) / "untracked" / "newfile.txt").read_text() == "new\n", repr(cw_saved))

# A check that passes only with edits it made is not a pass: no tree is recorded for it.
ac = Box("autofix-check")
ac_run = heal._run_check(ac.ctx, "fast", "echo fixed >> README.md && exit 0")
h.test_result("autofix: a check that passes only by changing files is not a pass",
              not ac_run.ok and ac_run.tree == "" and gitops.changed_files(ac.clone) == []
              and "passed only by changing files" in Path(ac_run.output_path).read_text(), repr(ac_run))

# A passing check that only leaves new, un-ignored files stops at once and names them.
nf = Box("new-files")
try:
    heal._run_check(nf.ctx, "fast", "echo r > report.xml && exit 0")
    nf_stop = None
except FlowStop as exc:
    nf_stop = exc
h.test_result("new files: a passing check that only adds un-ignored files stops and names them",
              nf_stop is not None and nf_stop.cls == "environment" and nf_stop.resumable
              and "report.xml" in nf_stop.reason and ".gitignore" in nf_stop.reason
              and gitops.changed_files(nf.clone) == [], repr(nf_stop))

# #915 (7): in a linked worktree `.git` is a file, so the stop must name the exclude file git really reads.
linked = TMP / "new-files-linked"
sh(["git", "worktree", "add", "-q", "-b", "linked-915", str(linked)], nf.clone)
excl = Path(heal._exclude_file(linked))
h.test_result("#915: the exclude file named for a linked worktree is in the common git directory, where it can be "
              "written", excl.parent.is_dir() and excl.name == "exclude" and not str(excl).startswith(str(linked)),
              str(excl))
h.test_result("#915: the new-files stop names that exclude file", nf_stop is not None
              and str(Path(heal._exclude_file(nf.clone))) in nf_stop.reason, repr(nf_stop))

# Saved copies of reverted check changes are capped.
for _ in range(heal._SAVED_COPIES + 2):
    heal._run_check(nf.ctx, "fast", "echo r > report.xml; exit 1")
h.test_result("new files: saved copies are capped",
              len(list((nf.ctx.flow.path / "driver-changes").iterdir())) == heal._SAVED_COPIES)

# A tree that was dirty before the check is left alone, and nothing is saved or reverted.
dt = Box("dirty-before")
(dt.clone / "README.md").write_text("human edit\n")
heal._run_check(dt.ctx, "fast", "echo x > check-made.txt; exit 1")
h.test_result("a tree dirty before a check is left untouched",
              (dt.clone / "README.md").read_text() == "human edit\n" and (dt.clone / "check-made.txt").exists()
              and dt.heals("driver-changes") == [])

# An install that rewrites a tracked file is committed as the driver's change, and the tree is left clean.
iw = Box("install-rewrites", install=True, files={"poetry.lock": "v1\n"})
(iw.ctl / "install.sh").write_text('echo ran >> "%s/install.log"\necho v2 > poetry.lock\n' % iw.ctl)
iw_head = iw.head()
iw_run = heal.install(iw.ctx, [])
h.test_result("install: a tracked file the install rewrites is committed as the driver's change",
              iw_run.ok and iw.head() != iw_head and iw.log_subjects()[0].startswith(
                  "Driver: the install command changed files") and gitops.changed_files(iw.clone) == [])

# A failed install that writes a tracked file does not move HEAD and leaves the file for the stop to name.
fi = Box("install-fails", install=True, files={"poetry.lock": "v1\n"})
(fi.ctl / "install.sh").write_text('echo half > poetry.lock\nexit 3\n')
fi_head = fi.head()
fi_run = heal.install(fi.ctx, [])
h.test_result("install: a failed install's half-written file is not committed",
              not fi_run.ok and fi.head() == fi_head and gitops.changed_files(fi.clone) == ["poetry.lock"])

# #915 §5: the files a failed install left are marked as the driver's, so the resume refusal offers to restore
# them first instead of only offering to commit them as the human's change.
from scripts.flow3 import engine as _engine915, record as _record915  # noqa: E402
from scripts.flow3.types import Event as _Event915  # noqa: E402
fl = Box("install-fails-leftovers", install=True, files={"poetry.lock": "v1\n"})
(fl.ctl / "install.sh").write_text('echo half > poetry.lock\necho x > half.tmp\nexit 3\n')
heal.install(fl.ctx, [])
fl_dirty = gitops.changed_files(fl.clone)
fl_refusal = _engine915._dirty_refusal(fl.flow, _Event915(kind="resume")) or ""
h.test_result("install (#915): the refusal names a failed install's leftovers as the driver's and offers restore first",
              "left by the failed install" in fl_refusal and "checkout HEAD -- poetry.lock" in fl_refusal
              and "clean -f -- half.tmp" in fl_refusal
              and fl_refusal.index("Restore them") < fl_refusal.index("--commit"), fl_refusal)
fl_restore = _record915.install_leftovers_restore(fl.flow, fl_dirty)
subprocess.run(fl_restore, shell=True, check=True)
h.test_result("install (#915): the offered restore leaves the tree clean", gitops.changed_files(fl.clone) == [])
# A leftover the human has edited since is theirs: no restore is offered.
fl2 = Box("install-fails-edited", install=True, files={"poetry.lock": "v1\n"})
(fl2.ctl / "install.sh").write_text('echo half > poetry.lock\nexit 3\n')
heal.install(fl2.ctx, [])
(fl2.clone / "poetry.lock").write_text("the human's fix\n")
fl2_refusal = _engine915._dirty_refusal(fl2.flow, _Event915(kind="resume")) or ""
h.test_result("install (#915): a leftover edited since is not offered for restore",
              "left by the failed install" not in fl2_refusal and "--commit" in fl2_refusal, fl2_refusal)
# A passing install clears the mark.
(fl2.ctl / "install.sh").write_text('exit 0\n')
sh(["git", "checkout", "HEAD", "--", "poetry.lock"], fl2.clone)
heal.install(fl2.ctx, [])
h.test_result("install (#915): a passing install clears the leftover mark",
              not (fl2.flow.data("install_leftovers") or {}).get("paths"))

# #922: an install's rewrite of a manifest protected under another case is not committed as the driver's change.
ip = Box("install-protected-case", install=True, files={"poetry.lock": "v1\n"}, protected=["POETRY.lock"])
(ip.ctl / "install.sh").write_text('echo v2 > poetry.lock\n')
ip_head = ip.head()
heal.install(ip.ctx, [])
h.test_result("install (#922): a manifest protected in another case is not committed",
              ip.head() == ip_head, ip.log_subjects()[:2])

# Salvage: when the revert fails, nothing is committed and the tree stays dirty.
sv = Box("salvage-fails")
(sv.clone / "locked.txt").write_text("out of bounds\n")
sv_head = sv.head()
_real_revert = gitops.revert_paths


def _revert_boom(cwd: Path, paths: List[str]) -> None:
    raise gitops.GitError("index.lock is held")


gitops.revert_paths = _revert_boom  # type: ignore[assignment]
try:
    heal._salvage(sv.ctx, ["src/"], [], "unit sv")
finally:
    gitops.revert_paths = _real_revert  # type: ignore[assignment]
h.test_result("salvage: when the revert fails, HEAD does not move and the out-of-bounds file stays dirty",
              sv.head() == sv_head and "locked.txt" in gitops.changed_files(sv.clone))

# A rejected partial commit: the stop says the work is left uncommitted, and the stop in flight is kept.
rb = Box("partial-hook")
reject_hook(rb)
rb.script([{"write_files": {"src/a.py": "x\n"}, "output": blocked("human", "a decision", "needs one")}])
rb_stop = None
try:
    heal.write_call(rb.ctx, work_spec(rb), ["src/"], [], "unit rb")
except FlowStop as exc:
    rb_stop = exc
h.test_result("partial commit: a rejected commit keeps the blocked stop and says the work is uncommitted",
              rb_stop is not None and rb_stop.cls == "human"
              and any("the commit failed; the work is left uncommitted" in t for t in rb_stop.tried),
              repr(rb_stop and rb_stop.tried))

# F19: an install that rewrites a lockfile and is committed by the driver does not count as a manifest change,
# so a later blocked fixer's environment need still runs the install.
f19 = Box("f19-driver-install", install=True, files={"poetry.lock": "v1\n"})
(f19.ctl / "install.sh").write_text('echo ran >> "%s/install.log"\necho v2 > poetry.lock\n' % f19.ctl)
heal.install(f19.ctx, [])
f19_blocked = heal.Blocked("environment", "a tool is missing", evidence=None, tried=[])
f19_blocked.needs = "environment"
f19_healed = heal._install_for_blocked_fixer(f19.ctx, f19_blocked, [], False, "fast", f19.ctx.cfg.check_fast,
                                             heal.check_queue.PRIORITY_NORMAL)
h.test_result("F19: a driver-committed lockfile does not stop the blocked fixer's install",
              f19.installs() == 2 and f19_healed is not None, "installs=%d" % f19.installs())


# -- saved copies of reverted changes: bytes kept exactly, and git apply restores them -------------------
def round_trip(name: str, path: str, before: bytes, after: bytes) -> Any:
    """Commit `before`, write `after`, save the copy, revert, then git apply the saved patch. (ok, stderr)."""
    b = Box(name)
    (b.clone / path).write_bytes(before)
    sh(["git", "add", "-A"], b.clone)
    sh(["git", "commit", "-q", "-m", "seed " + name], b.clone)
    (b.clone / path).write_bytes(after)
    dest = Path(heal._save_discarded(b.ctx, [path]))
    sh(["git", "checkout", "--", path], b.clone)
    applied = subprocess.run(["git", "apply", str(dest / "tracked.patch")], cwd=str(b.clone),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    restored = (b.clone / path).read_bytes() == after
    return applied.returncode == 0 and restored, applied.stderr.decode("utf-8", "replace")[:200]


rt_bin_ok, rt_bin_err = round_trip("save-binary", "img.bin", b"\x89PNG\x00\x01\x02\xff\xfe", b"\x00\xff\x10\x80\x00\x7f\r\n")
h.test_result("save: a binary change is saved in full, and git apply restores it", rt_bin_ok, rt_bin_err)
rt_crlf_ok, rt_crlf_err = round_trip("save-crlf", "notes.txt", b"a\r\nb\r\nc\r\n", b"a\r\nB\r\nc\r\n")
h.test_result("save: a CRLF change is saved byte for byte, and git apply restores it", rt_crlf_ok, rt_crlf_err)
rt_blank_ok, rt_blank_err = round_trip("save-blank", "blank.txt", b"x\nkeep\n \n\n \n", b"y\nkeep\n \n\n \n")
h.test_result("save: a last hunk ending in a blank context line is kept, and git apply restores it",
              rt_blank_ok, rt_blank_err)
rt_latin_ok, rt_latin_err = round_trip("save-latin1", "latin.txt", b"caf\xe9\n", b"caf\xe9 au lait\n")
h.test_result("save: a non-UTF-8 text change is saved and git apply restores it", rt_latin_ok, rt_latin_err)

# A revert that raises: the note says the revert failed and the changes are still there; nothing says they were reverted.
rf = Box("revert-fails")


def _revert_raises(cwd: Path, paths: List[str]) -> None:
    raise gitops.GitError("index.lock is held")


_real_revert_for_rf = gitops.revert_paths
gitops.revert_paths = _revert_raises  # type: ignore[assignment]
try:
    rf_run = heal._run_check(rf.ctx, "fast", "echo more >> README.md && exit 0")
finally:
    gitops.revert_paths = _real_revert_for_rf  # type: ignore[assignment]
rf_text = Path(rf_run.output_path).read_text()
h.test_result("revert fails: the note says the revert failed and the changes are still in the worktree",
              not rf_run.ok and "the revert failed" in rf_text and "still in the worktree" in rf_text
              and "were reverted" not in rf_text and (rf.clone / "README.md").read_text() == "hi\nmore\n",
              repr(rf_text[-300:]))
# A save that raises: nothing is reverted, and the note says the changes were not reverted.
sf = Box("save-fails")


def _save_raises(ctx: Any, files: List[str]) -> str:
    raise gitops.GitError("disk full")


_real_save_for_sf = heal._save_discarded
heal._save_discarded = _save_raises  # type: ignore[assignment]
try:
    sf_run = heal._run_check(sf.ctx, "fast", "echo more >> README.md && exit 0")
finally:
    heal._save_discarded = _real_save_for_sf  # type: ignore[assignment]
sf_text = Path(sf_run.output_path).read_text()
h.test_result("save fails: nothing is reverted, and the note says the changes were not reverted",
              not sf_run.ok and (sf.clone / "README.md").read_text() == "hi\nmore\n"
              and "were not reverted" in sf_text and "saved at" not in sf_text, repr(sf_text[-300:]))

# F19: the branch commits its own lockfile change, then a _heal_environment install rewrites that lockfile. The
# driver's commit must not record the file as its own, so _manifests_changed still reports the branch's change.
bl = Box("f19-branch-lock", install=True, files={"poetry.lock": "v1\n"})
(bl.clone / "poetry.lock").write_text("v-branch\n")
sh(["git", "commit", "-qam", "branch changes the lock"], bl.clone)
(bl.ctl / "install.sh").write_text('echo ran >> "%s/install.log"\necho v2 > poetry.lock\n' % bl.ctl)
bl_out = bl.ctl / "missing.out"
bl_out.write_text("ModuleNotFoundError: No module named 'foo'\n")
bl_cmd = "python3 %s/check.py %s" % (bl.ctl, bl.ctl)
bl_missing = CheckRun(ok=False, command=bl_cmd, mode="fast", exit_code=1, timed_out=False, duration_secs=0.0,
                      tree="", output_path=str(bl_out), trimmed="ModuleNotFoundError: No module named 'foo'\n")
heal._heal_environment(bl.ctx, bl_missing, "fast", bl_cmd, [])
h.test_result("F19: an install that rewrites a branch's own lockfile change leaves _manifests_changed True",
              bl.installs() == 1 and heal._manifests_changed(bl.ctx) is True, "installs=%d" % bl.installs())

# F9: install auto-commit commits only tracked, unprotected manifests/lockfiles; protected, untracked and
# non-manifest changes stay dirty (action plan Decision 1 A)
f9 = Box("f9-install-protected-untracked", install=True,
         files={"poetry.lock": "v1\n", "package.json": "{}\n", "src.py": "x = 1\n"}, protected=["package.json"])
(f9.ctl / "install.sh").write_text(
    'echo ran >> "%s/install.log"\necho v2 > poetry.lock\necho changed > package.json\n'
    'echo "x = 2" > src.py\necho new > go.sum\n' % f9.ctl)
f9_head = f9.head()
f9_run = heal.install(f9.ctx, [])
f9_changed = sorted(gitops.changed_files(f9.clone))
f9_committed = sh(["git", "diff", "--name-only", f9_head, "HEAD"], f9.clone).splitlines()
h.test_result("F9: install commits only tracked unprotected manifests; protected, untracked and other files stay dirty",
              f9_run.ok and f9_committed == ["poetry.lock"] and f9_changed == ["go.sum", "package.json", "src.py"],
              "committed=%s changed=%s" % (f9_committed, f9_changed))

# F10: clean-sample guard prevents revert of a tree that was dirty before the check
cs = Box("f10-clean-sample-guard", files={"sample.txt": "original\n"})
(cs.clone / "sample.txt").write_text("user edit\n")
try:
    heal._run_check(cs.ctx, "fast", "echo x > check-made.txt; exit 0")
    cs_ok = True
except FlowStop:
    cs_ok = False
h.test_result("F10: clean-sample guard: a tree dirty before the check is not reverted on pass",
              cs_ok and (cs.clone / "sample.txt").read_text() == "user edit\n",
              "ok=%s content=%s" % (cs_ok, (cs.clone / "sample.txt").read_text()))

# F10: tree-unreadable downgrade: the check passes, then the tree cannot be read, so the pass is not a pass
tu = Box("f10-tree-unreadable")
_real_changed = gitops.changed_files
_tu_calls = {"n": 0}


def _changed_after_sample_fails(cwd: Path) -> List[str]:
    _tu_calls["n"] += 1
    if _tu_calls["n"] >= 2:  # call 1 is the clean sample at check start; every later read fails
        raise gitops.GitError("Permission denied")
    return _real_changed(cwd)


gitops.changed_files = _changed_after_sample_fails  # type: ignore[assignment]
try:
    tu_run = heal._run_check(tu.ctx, "fast", "exit 0")
finally:
    gitops.changed_files = _real_changed  # type: ignore[assignment]
tu_events = [e for e in tu.flow.events() if e["kind"] == "check"]
h.test_result("F10: tree-unreadable: a pass whose tree cannot be read afterwards is downgraded to not a pass",
              not tu_run.ok and tu_run.tree == "" and "could not be read" in tu_run.trimmed
              and tu_events[-1].get("rejected") == "tree-unreadable" and _tu_calls["n"] == 2,
              "ok=%s tree=%r calls=%d events=%r" % (tu_run.ok, tu_run.tree, _tu_calls["n"], tu_events))
h.test_result("check event: carries duration_secs and queue_wait_secs, rounded to 0.1 s (#983)",
              all(isinstance(tu_events[-1].get(k), float) and round(tu_events[-1][k], 1) == tu_events[-1][k]
                  for k in ("duration_secs", "queue_wait_secs")), repr(tu_events[-1]))

# A routine setup install (the worktree stage's call) is not a heal: no heal event is written.
ni = Box("install-no-heal", install=True)
heal.install(ni.ctx, [])
h.test_result("install: a routine setup install writes no heal event",
              ni.installs() == 1 and [e for e in ni.flow.events() if e["kind"] == "heal"] == [],
              repr([e["kind"] for e in ni.flow.events()]))


if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
