#!/usr/bin/env python3
"""Tests for a split proposal stored before test specs were assigned (#1144): with nothing filed the proposal is
asked for again; once filing has started the stored tickets are filed, each with a Tests section saying test specs
were not assigned. No real model is called: the fake claude binary answers."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-split-legacy-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, heal, plan_split, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan_split_step, worktree  # noqa: E402
from scripts.flow3.types import Answer, FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 plan split legacy proposal")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_ctx(issue):
    """A sandbox repo with a local-provider issue, a flow and a ready worktree."""
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    text = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: false}\n"
    (clone / ".claude" / "flow.yaml").write_text(text)
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(text)
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Big ticket\n\n\nAdd many things.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Big ticket", clone)
    ctx = context.build(flow)
    worktree.run(ctx)
    return ctx


def big_plan(n=6):
    units = []
    for i in range(1, n + 1):
        u = {"id": "u%d" % i, "title": "Part %d" % i, "files": ["src/m%d.py" % i], "steps": ["do it"],
             "acceptance": ["c1"]}
        if i > 1:
            u["after"] = ["u%d" % (i - 1)]
        units.append(u)
    return {"goal": "Add many things", "non_goals": [], "acceptance_criteria": [{"id": "c1", "text": "It works"}],
            "units": units, "interfaces": [],
            "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_m1.py",
                           "home": "tests/test_m1.py"}]}


def tickets(with_tests):
    rows = [
        {"title": "Split A", "summary": "The first half.", "units": ["u1", "u2", "u3"], "after": []},
        {"title": "Split B", "summary": "The second half.", "units": ["u4", "u5", "u6"], "after": [0]},
    ]
    if with_tests:
        rows[0]["tests"] = ["t1"]
        rows[1]["tests"] = []
    return {"tickets": rows, "why": "Each half ships alone."}


def calls_of(role):
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if r["role"] == role]


def run_split(issue, state, script_calls):
    """Run check() on a stored split state; return (stop, {title: body}, plan data, card ids asked)."""
    ctx = make_ctx(issue)
    asked = []
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": script_calls, "default": {"output": {"gaps": []}}}))
    d = {"syn": {"status": "done", "plan": big_plan(6), "questions": []}, "session": "SYN-SESSION", "split": state}
    save = lambda dd: ctx.flow.set_data("plan", dd)  # noqa: E731
    real_create = ctx.provider.create_issue
    bodies = {}

    def spy(title, body, depends_on=()):
        bodies[title] = body
        return real_create(title, body, depends_on=depends_on)

    ctx.provider.create_issue = spy  # type: ignore[method-assign]
    stop = None

    def settle(ctx_, d_, cards, *rest):
        asked.extend(c["id"] for c in cards)
        if [c["id"] for c in cards] == [plan_split.SPLIT_ID]:
            return {plan_split.SPLIT_ID: Answer(plan_split.SPLIT_ID, "split", "Split", "human")}
        return None

    try:
        plan_split_step.check(ctx, d, settle, save)
    except FlowStop as exc:
        stop = exc
    return stop, bodies, d, asked


# Nothing filed: the stored proposal has no `tests`, so a new one is asked for and its tests are used.
stop1, bodies1, d1, asked1 = run_split(
    901, {"proposal": tickets(False), "choice": "split"},
    [{"role": "plan_split", "output": tickets(True)}])
h.test_result("stored proposal without tests and nothing filed: re-proposed once, then filed",
              len(calls_of("plan_split")) == 1 and stop1 is not None and stop1.cls == "split"
              and all("tests" in t for t in d1["split"]["proposal"]["tickets"])
              and set(bodies1) == {"Split A", "Split B"} and asked1 == [plan_split.SPLIT_ID],
              repr((stop1, list(bodies1))))

# Filing already started: no new proposal; each ticket says test specs were not assigned.
stop2, bodies2, d2, asked2 = run_split(
    902, {"proposal": tickets(False), "choice": "split", "filed": [{"intent": "file", "title": "Split A"}]}, [])
h.test_result("stored proposal without tests and filing started: not re-proposed",
              len(calls_of("plan_split")) == 0 and stop2 is not None and stop2.cls == "split"
              and set(bodies2) == {"Split A", "Split B"} and asked2 == [],
              repr((stop2, list(bodies2))))
h.test_result("filed bodies have a Tests section saying test specs were not assigned",
              all("Tests" in b and "not assigned" in b for b in bodies2.values()), repr(bodies2))

heal._sleep, runner._sleep = _REAL_SLEEPS  # type: ignore[assignment]
h.summarize_and_exit()
