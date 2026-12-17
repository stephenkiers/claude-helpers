#!/usr/bin/env python3
"""The plan stage rejects unit-file entries written as prose (#1237). The fake claude binary answers."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, heal, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan, worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

PROSE = "docs/adr (ADR-NNNN file holding the amendment)"

h = Harness("Flow v3 plan file entries (#1237)")


def plan_doc(unit_files=("src/mod.py",), edit="tests/a.py", test_file="tests/my tests.py"):
    return {
        "goal": "Add the thing",
        "non_goals": [],
        "acceptance_criteria": [{"id": "c1", "text": "The thing works"}, {"id": "c2", "text": "The thing is tested"}],
        "units": [
            {"id": "u1", "title": "Core", "files": ["src/mod.py"], "steps": ["write it"], "acceptance": ["c1"]},
            {"id": "u2", "title": "Tests", "files": ["tests/test_new_mod.py"] + [f for f in unit_files if f != "src/mod.py"],
             "steps": ["test it"], "acceptance": ["c2"], "after": ["u1"]},
        ],
        "interfaces": [],
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": test_file, "home": "tests/test_mod.py"}],
        "existing_test_edits": [{"file": edit, "why": "it asserts the old behaviour"}],
    }


# ---- T3: entry_errors ------------------------------------------------------------------------------
TRACKED = ["src/mod.py", "docs/adr/0001.md", "tests/a.py", "tests/b.py", "tests/my tests.py"]


def errors_of(doc):
    check = getattr(plan, "entry_errors", None)
    return None if check is None else check(doc, TRACKED)


good = errors_of(plan_doc())
h.test_result("T3: real and plausible new entries, and a tracked test_file with a space, give no errors",
              good == [], repr(good))

bad = errors_of(plan_doc(unit_files=(PROSE,), edit="tests/a.py, b.py", test_file="tests/x.py, tests/y.py")) or []
h.test_result("T3: one error for each bad entry", len(bad) == 3, repr(bad))
for entry, names in [(PROSE, ("u2",)),
                     ("tests/a.py, b.py", ("existing_test_edits",)),
                     ("tests/x.py, tests/y.py", ("test_file", "test_spec"))]:
    mine = [e for e in bad if entry in e]
    h.test_result("T3: the error quotes %r and names %s" % (entry, " or ".join(names)),
                  len(mine) == 1 and any(n in mine[0] for n in names), repr(bad))


# ---- T4: the plan stage sends a prose entry back once ------------------------------------------------
def make_ctx(issue):
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    text = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: false}\n"
    seeded_repo(TMP, origin, clone, {
        ".claude/flow.yaml": text, "README.md": "hi\n",
        "docs/principles.md": "# Goal\nA small tool.\n", "docs/adr/0001.md": "keep one helper\n"})
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(text)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Plan ticket\n\n\nAdd a thing to src/mod.py.\n")
    ctx = context.build(FlowDir.create(repoconfig.repo_name(clone), issue, "Plan ticket", clone))
    worktree.run(ctx)
    return ctx


def run_plan(issue, first, second):
    """Run the plan stage with two scripted syntheses; return (result, stop, calls)."""
    ctx = make_ctx(issue)
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()

    def synth(doc):
        return {"role": "plan_synthesis", "output": {"status": "done", "plan": doc}}

    calls = [{"role": "plan_selector", "output": {"stakes": {"summary": "a small change.", "level": "low"},
                                                  "experts": [{"name": "Rachel", "why": "reuse"}]}}]
    calls += [{"role": "north_star_scout", "label": lens,
               "output": {"sources_read": ["docs/principles.md"], "unreadable": [], "related": []}}
              for lens in ("adrs", "docs")]
    calls += [synth(first), {"role": "plan_auditor", "output": {"verdict": "pass"}}, synth(second)]
    SCRIPT.write_text(json.dumps({"calls": calls, "default": {"output": {"advice": ["x"]}}}))
    result = stop = None
    try:
        result = plan.run(ctx)
    except FlowStop as exc:
        stop = exc
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return result, stop, rows


def of_role(rows, *roles):
    return [r for r in rows if r["role"] in roles]


prose_plan = plan_doc(unit_files=(PROSE,), edit="README.md", test_file="tests/test_new_mod.py")
fixed_plan = plan_doc(unit_files=("docs/adr/",), edit="README.md", test_file="tests/test_new_mod.py")

result, stop, rows = run_plan(301, prose_plan, fixed_plan)
syn = of_role(rows, "plan_synthesis")
h.test_result("T4: a prose entry is sent back once, quoted in the gaps, and the corrected plan is accepted",
              stop is None and result is not None and result.kind == "done" and len(syn) == 2
              and "--resume" in syn[1]["argv"] and PROSE in syn[1]["prompt"],
              repr((result, stop and stop.reason, len(syn))))
h.test_result("T4: no implementer or test-author call for the corrected plan",
              of_role(rows, "implementer", "test_author") == [])

result, stop, rows = run_plan(302, prose_plan, prose_plan)
syn = of_role(rows, "plan_synthesis")
h.test_result("T4: a second invalid plan stops, naming the entry",
              stop is not None and PROSE in stop.reason and len(syn) == 2,
              repr((result, stop and stop.reason, len(syn))))
h.test_result("T4: no implementer or test-author call when the plan stops",
              of_role(rows, "implementer", "test_author") == [])

h.summarize_and_exit()
