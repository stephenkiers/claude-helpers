#!/usr/bin/env python3
"""T24: a stored human-step result reaches the plan and implementer prompts inside its fence, and there is no
results section when nothing is stored. No real model is called: the fake claude binary answers."""

import _test_harness  # noqa: F401  (isolates direct runs)

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flow3_implement_common import TMP, Box, w  # noqa: E402

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import context, repoconfig  # noqa: E402
from scripts.flow3.steps import implement, plan  # noqa: E402

h = Harness("flow3 plan human steps")

RESULT = "proj-alpha-123456"
NOW = "2026-12-26T10:00:00+00:00"
BODY = ("# Plan ticket\n\nAdd a thing to src/mod.py.\n\n## Human steps\n"
        "- [ ] Create the cloud project\n  Bring back: the project ID\n")
PICKED = ["Rachel", "Tara TypeSafe", "Uncle Bob"]
PLAN = {"goal": "Add the thing", "non_goals": [],
        "acceptance_criteria": [{"id": "c1", "text": "The thing works"}],
        "units": [{"id": "u1", "title": "Core", "files": ["src/mod.py"], "steps": ["write it"], "acceptance": ["c1"]}],
        "interfaces": [],
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_mod.py",
                       "home": "tests/test_mod.py"}]}
CALLS = ([{"role": "plan_selector", "output": {"stakes": {"summary": "A small change.", "level": "low"},
                                               "experts": [{"name": n, "why": "w"} for n in PICKED]}}]
         + [{"role": "north_star_scout", "label": lens,
             "output": {"sources_read": ["docs/principles.md"], "unreadable": [], "related": []}}
            for lens in ("adrs", "docs")]
         + [{"role": "plan_synthesis", "output": {"status": "done", "plan": PLAN}},
            {"role": "plan_auditor", "output": {"verdict": "pass"}},
            w("unit-u1", "src/mod.py")])
ROLES = ("plan_expert", "plan_synthesis", "implementer")


def run_stages(name, result):
    """Sync the ticket's step, complete it when `result` is given, run plan then implement; returns (flow, prompts)."""
    box = Box(name, files={"docs/principles.md": "# Goal\nA small tool.\n"})
    config = (box.clone / ".claude" / "flow.yaml").read_text() + "questions: {trust: normal, confirm_plan: false}\n"
    external = repoconfig.external_config_file(box.clone)
    external.parent.mkdir(parents=True, exist_ok=True)
    external.write_text(config)
    issues = TMP / (name + "-origin.git") / "flow3" / "issues"
    issues.mkdir(parents=True, exist_ok=True)
    (issues / "1.md").write_text(BODY)
    box.script(CALLS, default={"output": {"advice": ["x"]}})
    ctx = context.build(box.flow)

    from scripts.flow3 import human_steps as hs  # imported here so a missing module is reported as a failure
    book = hs.sync(box.flow, ctx.provider.get_issue(1))
    if result:
        hs.complete(box.flow, book.steps[0].id, result, now=NOW)

    plan.run(ctx)
    box.flow.set_data("spec_tests", {"files": [], "commit": None, "skipped": "not needed here"})
    implement.run(context.build(box.flow))
    prompts = {role: [c["prompt"] for c in box.launches() if c["role"] == role] for role in ROLES}
    return box.flow, prompts


def fence_pattern(flow):
    """A regex for the results block with any tag: the words that differ between two renderings are the tag."""
    from scripts.flow3 import human_steps as hs
    one, two = (re.split(r"([\w-]+)", hs.results_block(flow).strip()) for _ in range(2))
    return "".join(re.escape(a) if a == b else r"[\w-]+" for a, b in zip(one, two))


try:
    flow, with_result = run_stages("hs-result", RESULT)
    pattern = fence_pattern(flow)
    for role in ROLES:
        prompts = with_result[role]
        h.test_result("T24: the %s prompt holds the stored result inside its fence" % role,
                      bool(prompts) and RESULT in pattern.replace("\\", "")
                      and all(re.search(pattern, p) for p in prompts), "%d prompts" % len(prompts))

    # the block's own sentences (not the result, not the tag lines) must be absent when nothing is stored
    from scripts.flow3 import human_steps as hs
    first, second = (hs.results_block(flow).splitlines() for _ in range(2))
    wording = [a for a, b in zip(first, second) if a == b and len(a.split()) >= 4 and RESULT not in a]
    empty_flow, without = run_stages("hs-none", None)
    h.test_result("T24: the block has wording of its own to look for", bool(wording), repr(first))
    for role in ROLES:
        prompts = without[role]
        h.test_result("T24: the %s prompt has no results section when there are no results" % role,
                      bool(prompts) and not any(line in p for p in prompts for line in wording)
                      and not any(re.search(r"(?im)^#+ .*\bresults?\b", p) for p in prompts),
                      "%d prompts" % len(prompts))
except Exception as exc:
    h.test_result("T24 raised", False, repr(exc))

h.summarize_and_exit()
