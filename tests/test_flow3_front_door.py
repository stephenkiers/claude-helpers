#!/usr/bin/env python3
"""The /flow3 skill doc teaches waiting for a started flow, and the CLI backs it."""
import contextlib
import io
import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

# Deliberate coupling to the private _parser: the doc's --wait claims are only
# true if the real argument parser accepts (or refuses) exactly those flags.
import scripts.flow3.cli as cli_mod  # noqa: E402
from scripts.flow3.cli import CliError, _parser, split_reply  # noqa: E402
from scripts.flow3.types import Event  # noqa: E402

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

# T4: the driver's sentinel lines, printed by the real _run for each state.
# The doc's re-invocation rules must name the exact line the CLI prints.
FLOW_NAME = "629-demo"


class _StubFlow:
    name = FLOW_NAME

    def get(self, key, default=None):
        return {"issue": 629}.get(key, default)


def _run_capture(kind):
    """Run cli._run with engine.run_flow stubbed to return `kind`; return (rc, stdout)."""
    real = cli_mod.engine.run_flow
    cli_mod.engine.run_flow = lambda *a, **k: SimpleNamespace(kind=kind)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = cli_mod._run(_StubFlow(), Event("start"), {}, lambda f: None)
    finally:
        cli_mod.engine.run_flow = real
    return rc, buf.getvalue()


PRINTED = {
    "park": "%s: waiting for you." % FLOW_NAME,
    "merge_gate": "%s: ready to merge." % FLOW_NAME,
    "finish": "%s: merged and done." % FLOW_NAME,
}
for kind, line in PRINTED.items():
    rc, out = _run_capture(kind)
    first = out.splitlines()[0] if out.splitlines() else ""
    h.test_result(f"_run prints {line!r} for {kind}", rc == 0 and first.startswith(line))
    h.test_result(f"doc quotes {line.split(': ', 1)[1].rstrip('.')!r} from the printed line",
                  line.split(": ", 1)[1].rstrip(".") in SECTION)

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

# T9: the doc's split rule, pinned to split_reply.
EXAMPLE = "#629: q-629-plan: go\n#631: keep the old flag\n"
h.test_result("doc example splits into the two blocks",
              split_reply(EXAMPLE) == [(629, "q-629-plan: go"), (631, "keep the old flag")])
h.test_result("doc example's header text is quoted in the doc",
              "#631: keep the old flag" in DOC)
h.test_result("one optional space after the colon is dropped, a second is kept",
              split_reply("#2:  x\n") == [(2, " x")])
h.test_result("a header with no space after the colon still splits",
              split_reply("#3:go\n") == [(3, "go")])
h.test_result("one optional tab after the colon is dropped like a space",
              split_reply("#2:\tx\n") == [(2, "x")])
h.test_result("only one whitespace character after the colon is consumed",
              split_reply("#2: \tx\n") == [(2, "\tx")])
h.test_result("a tab after the colon is dropped with no space following",
              split_reply("#4:\tx\n") == [(4, "x")])
h.test_result("a header with empty text followed by a blank line and body",
              split_reply("#5:\n\nbody\n") == [(5, "body")])
h.test_result("multi-line block keeps inner text and trims edge blank lines",
              split_reply("#1: a\n\n\nline2\n\n#2: b\n") == [(1, "a\n\n\nline2"), (2, "b")])
h.test_result("blank lines before the first header are ignored",
              split_reply("\n\n#1: a\n") == [(1, "a")])
h.test_result("split_reply puts text before the first header under issue 0 (cmd_reply refusal not checked here)",
              split_reply("hello\n#1: a\n")[0] == (0, "hello"))
h.test_result("split_reply returns a repeated issue twice (cmd_reply refusal not checked here)",
              [n for n, _ in split_reply("#1: a\n#1: b\n")] == [1, 1])

h.summarize_and_exit()
