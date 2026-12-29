#!/usr/bin/env python3
"""The "ready to merge." message and the inbox say the gate shows which checks passed."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

os.environ["FLOW3_HOME"] = str(Path(temp_dir(prefix="flow3-ready-")).resolve() / "home")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, inbox, watch  # noqa: E402
from scripts.flow3.types import Event  # noqa: E402

h = Harness("Flow v3 ready wording")

SAYS = re.compile(r"gate( screen)? shows which checks passed", re.IGNORECASE)


class _StubFlow:
    name = "629-demo"

    def get(self, key, default=None):
        return {"issue": 629, "repo": "acme.widgets"}.get(key, default)


def cli_message():
    real = cli.engine.run_flow
    cli.engine.run_flow = lambda *a, **k: SimpleNamespace(kind="merge_gate")
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            cli._run(_StubFlow(), Event("start"), {}, lambda f: None)
    finally:
        cli.engine.run_flow = real
    return out.getvalue()


for source, message in (("the driver", cli_message()), ("wait", watch.render(_StubFlow(), "merge-gate"))):
    h.test_result("%s keeps the ready prefix" % source, message.startswith("629-demo: ready to merge."), message)
    h.test_result("%s says the gate shows which checks passed" % source, bool(SAYS.search(message)), message)


ITEM = {"issue": 629, "title": "Demo", "since": "2026-01-02T03:04:05+00:00", "score": 0}
GATE = dict(ITEM, see="python3 -m scripts.flow3 gate 629")
QUESTION = dict(ITEM, issue=630, markdown="Pick one", note="")


def inbox_text(gates, questions):
    return inbox.render({"flows": [], "today": {"date": "2026-01-02", "cost_usd": 0.0, "flows": 0},
                         "questions": questions, "merge_gates": gates, "stops": [], "human_steps": []})


with_gates = inbox_text([GATE], [])
h.test_result("inbox with a gate says the gate shows which checks passed", bool(SAYS.search(with_gates)), with_gates)
for name, text in (("only a question waits", inbox_text([], [QUESTION])), ("nothing waits", inbox_text([], []))):
    h.test_result("inbox has no extra line when %s" % name, not SAYS.search(text), text)

h.summarize_and_exit()
