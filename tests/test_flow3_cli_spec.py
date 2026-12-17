#!/usr/bin/env python3
"""Spec test for `answer` with nothing left to answer (#1232): only the directions the voice agent finds are kept.
The voice agent is the fake claude binary. One git sandbox is shared by both flows."""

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
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import cli, context, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

h = Harness("Flow v3 answer with no open cards")
ORIGIN, CLONE = TMP / "origin.git", TMP / "clone"
seeded_repo(TMP, ORIGIN, CLONE, {".claude/flow.yaml": "provider: local\ncheck: {full: 'true'}\n"})
(ORIGIN / "flow3" / "issues").mkdir(parents=True)


def make_flow(issue):
    (ORIGIN / "flow3" / "issues" / ("%d.md" % issue)).write_text("# T%d\n\nDo it.\n" % issue)
    return FlowDir.create(repoconfig.repo_name(CLONE), issue, "T%d" % issue, CLONE)


def voice_says(directions):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed")):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"default": {"output": {
        "answers": [], "directions": directions, "unplaced": []}}}))


def test_no_open_cards_keeps_only_directions():
    rule = "Never add a background daemon"
    text = "Thanks, that all looks fine. From now on never add a background daemon."
    cases = [
        (1, [{"text": rule}], [rule], "one direction found"),
        (2, [], [], "no direction found"),
    ]
    for issue, found, expected, why in cases:
        flow = make_flow(issue)
        voice_says(found)
        _, send = cli._apply(flow, text, context.build)
        saved = [d.get("text") for d in flow.get("directions") or []]
        h.test_result("T5: with no open cards and %s, only the agent's directions are saved" % why,
                      saved == expected, repr(saved))
        h.test_result("T5: with no open cards and %s, nothing is restarted" % why, send is False, repr(send))


test_no_open_cards_keeps_only_directions()
h.summarize_and_exit()
