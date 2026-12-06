#!/usr/bin/env python3
"""Tests for questions.amend_plan_interfaces: an accepted multi-line shape is stored as written.

The renderer (plan_interfaces.interfaces_text) is checked only for not failing on the stored text.
"""

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

TMP = Path(tempfile.mkdtemp(prefix="flow3-amend-interfaces-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import plan_interfaces, questions  # noqa: E402

h = Harness("flow3 amend plan interfaces")


class _FakeFlow:
    """Stores the plan data the way ctx.flow.data / set_data do."""

    def __init__(self, plan: dict) -> None:
        self.store = {"plan": {"plan": plan}}

    def data(self, name: str) -> dict:
        return self.store[name]

    def set_data(self, name: str, value: dict) -> None:
        self.store[name] = value


plan = {"interfaces": []}
flow = _FakeFlow(plan)
ctx = SimpleNamespace(flow=flow)
shape = "@dataclass\nclass Row:\n    issue: int\n    title: str = ''\n"
answer = SimpleNamespace(shape=shape, text="")
questions.amend_plan_interfaces(ctx, "plan", {"id": "q1", "decision": "Row type"}, answer)

stored = flow.store["plan"]["plan"]["interfaces"]
h.test_result(
    "Test 1a: the stored signature keeps its newlines and spacing (stripped at the ends only)",
    len(stored) == 1 and stored[0]["signature"] == shape.strip(),
    repr(stored),
)

rendered = plan_interfaces.interfaces_text(flow.store["plan"]["plan"])
h.test_result(
    "Test 1b: the renderer still produces the addendum text from a multi-line signature",
    "Row type" in rendered and "class Row" in rendered,
    rendered,
)

h.summarize_and_exit()
