#!/usr/bin/env python3
"""T19: the suitability fixture file, and scripts/flow3-suitability-eval.py run against the fake claude binary.

The script runs from a copy of the checkout whose fixture file holds one case, so each run shows one mismatch.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
from _test_harness import Harness  # noqa: E402

h = Harness("flow3 suitability eval")
FIXTURE = Path("tests") / "fixtures" / "flow3_suitability_cases.json"
VERDICTS = {"fit", "not_fit", "has_human_steps", "unsure"}
KINDS = {"build", "experiment", "investigation", "human_action", "mixed", "unsure", None}


def test_fixture_file():
    cases = json.loads((ROOT / FIXTURE).read_text(encoding="utf-8"))
    bad = [c for c in cases
           if not (isinstance(c.get("text"), str) and c["text"].strip() and c.get("verdict") in VERDICTS
                   and "ticket_kind" in c and c["ticket_kind"] in KINDS and type(c.get("steps")) is int)]
    h.test_result("the fixture has cases, all with known values", isinstance(cases, list) and bool(cases) and not bad,
                  str(bad))


def test_eval_script():
    tmp = Path(temp_dir(prefix="flow3-suit-eval-")).resolve()
    tree = tmp / "checkout"
    for name in ("scripts", "prompts"):
        shutil.copytree(ROOT / name, tree / name, ignore=shutil.ignore_patterns("__pycache__"))
    (tree / FIXTURE).parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(tree)], check=True)

    answer = {"output": {"ticket_kind": "mixed", "reason": "It has manual steps.",
                         "steps": [{"do": "Rotate the key", "bring_back": "the new key id", "when": "before_build"},
                                   {"do": "Email the vendor", "bring_back": "the reply", "when": "before_merge"}]}}
    right = {"text": "Add the widget, rotate the key and email the vendor.",
             "verdict": "has_human_steps", "ticket_kind": "mixed", "steps": 2}
    # A failed call judges as unsure with no kind or steps: only check_failed can fail this case.
    unsure = {**right, "verdict": "unsure", "ticket_kind": None, "steps": 0}

    for number, (name, case, reply, want) in enumerate([
        ("a matching case passes", right, answer, 0),
        ("a wrong verdict fails", {**right, "verdict": "fit"}, answer, 1),
        ("a wrong kind fails", {**right, "ticket_kind": "build"}, answer, 1),
        ("a wrong step count fails", {**right, "steps": 3}, answer, 1),
        ("a failed call fails", unsure, {"mode": "api_error"}, 1),
    ]):
        (tree / FIXTURE).write_text(json.dumps([case]))
        script = tmp / ("fake-%d.json" % number)
        script.write_text(json.dumps({"default": reply}))
        log = tmp / ("log-%d.jsonl" % number)
        env = {**os.environ, "HOME": str(tmp / "userhome"), "FLOW3_HOME": str(tmp / ("home-%d" % number)),
               "FLOW3_CLAUDE_BIN": str(ROOT / "tests" / "flow3_fake_claude.py"),
               "FLOW3_FAKE_SCRIPT": str(script), "FLOW3_FAKE_LOG": str(log)}
        proc = subprocess.run([sys.executable, str(tree / "scripts" / "flow3-suitability-eval.py")],
                              cwd=str(tree), env=env, capture_output=True, text=True, timeout=120)
        out = proc.stdout + proc.stderr
        printed = want == 0 or bool(proc.stdout.strip() or proc.stderr.strip())
        h.test_result(name, proc.returncode == want and printed and log.exists() and "Traceback" not in out,
                      "exit %s, model called %s: %s" % (proc.returncode, log.exists(), out[-800:]))


for test in (test_fixture_file, test_eval_script):
    try:
        test()
    except Exception as exc:  # report a crash as a failure and still run the other test
        h.test_result(test.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
