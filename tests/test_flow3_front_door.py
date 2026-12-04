#!/usr/bin/env python3
"""The /flow3 skill doc teaches waiting for a started flow, and the CLI backs it."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

# Deliberate coupling to the private _parser: the doc's --wait claims are only
# true if the real argument parser accepts (or refuses) exactly those flags.
from scripts.flow3.cli import CliError, _parser  # noqa: E402

REPO_ROOT = ROOT
FLOW3_DOC = REPO_ROOT / "commands" / "flow3.md"
CLI_PY = REPO_ROOT / "scripts" / "flow3" / "cli.py"

h = Harness("Flow v3 front door")

DOC = FLOW3_DOC.read_text()
HEADING = "## Waiting for a started flow"


def section_of(text):
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip() == HEADING), None)
    if start is None:
        return ""
    out = []
    for ln in lines[start + 1:]:
        if ln.startswith("## "):
            break
        out.append(ln)
    return "\n".join(out)


SECTION = section_of(DOC)

# T1
h.test_result("doc has the waiting heading", HEADING in DOC)
h.test_result("the waiting section is not empty", bool(SECTION.strip()))

# T2
for needle in ["run_in_background: true", "answer <issue> --wait",
               "merge <issue> --merge --wait", "Exit 0 does not mean done",
               "Never poll", "never from the completion notice alone",
               "run `resume <issue>`"]:
    h.test_result(f"section contains {needle!r}", needle in SECTION)

# T3
h.test_result("section says status running and alive false together",
              "`status` is `running` and `alive` is `false`" in SECTION)

# T4
CLI_SRC = CLI_PY.read_text()
for phrase in ["waiting for you", "ready to merge", "merged and done"]:
    h.test_result(f"{phrase!r} is in the section and in cli.py",
                  phrase in SECTION and phrase in CLI_SRC)

# T5
for needle in ["Copy each block's text exactly", "text before the first header",
               "appears in two headers", "has no flow", "#629: q-629-plan: go"]:
    h.test_result(f"doc contains {needle!r}", needle in DOC)

# T6
for needle in ["never answer a merge gate", "Never choose an option for the human",
               "stop-screen <issue>"]:
    h.test_result(f"doc still contains {needle!r}", needle in DOC)

# T7
BAD = [re.compile(r"`(run|resume) [^`\n]*--wait"),
       re.compile(r"scripts\.flow3 (run|resume) [^\n]*--wait")]
h.test_result("doc never pairs run/resume with --wait",
              not any(p.search(DOC) for p in BAD))
h.test_result("regexes do not trip on fleet board / reply --wait",
              not any(p.search("`fleet board <fleet id> --wait` and `reply --wait`")
                      for p in BAD))


# T8
def parses(argv):
    try:
        _parser().parse_args(argv)
        return True
    except CliError:
        return False


for argv in (["answer", "629", "--wait"], ["reply", "--wait"],
             ["merge", "629", "--merge", "--wait"],
             ["merge", "629", "--send-back", "notes", "--wait"],
             ["merge", "629", "--stop", "--wait"]):
    h.test_result(f"parser accepts {' '.join(argv)}", parses(argv))
for argv in (["run", "629", "--wait"], ["resume", "629", "--wait"]):
    h.test_result(f"parser rejects {' '.join(argv)}", not parses(argv))

h.summarize_and_exit()
