#!/usr/bin/env python3
"""#1396: every stop card leads with plain wording, and the raw reason stays out of it.

``stop_copy.describe`` covers every class in STOP_CLASSES plus ``driver-died``; an unknown class gets the generic
wording, never the raw reason. The inbox item, the Needs you entry and the flow detail all carry it as ``copy``.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-stop-copy-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import stop_copy  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import STOP_CLASSES, FlowState  # noqa: E402
from scripts.tower import needs, reader  # noqa: E402

h = Harness("flow3 stop wording (#1396)")
FIELDS = ("headline", "what_happened", "recommended", "choices")

# --- every class has its own wording --------------------------------------------------------------------
missing = [c for c in STOP_CLASSES + ("driver-died",) if c not in stop_copy.known_classes()]
h.test_result("every stop class and driver-died has its own wording", not missing, "missing: %s" % missing)
generic_headline = stop_copy.GENERIC["headline"]
for cls in stop_copy.CLASSES:
    c = stop_copy.describe(cls, "")
    ok = (set(c) == set(FIELDS) and all(isinstance(c[k], str) and c[k].strip() for k in FIELDS[:3])
          and isinstance(c["choices"], list) and c["headline"] != generic_headline)
    h.test_result("%s: all four fields, its own headline" % cls, ok, repr(c))
    text = " ".join([c["headline"], c["what_happened"], c["recommended"]] + c["choices"])
    h.test_result("%s: no path, id or log text in the wording" % cls,
                  not re.search(r"/|\\|Traceback|\.py\b|[0-9a-f]{12}", text), text)
h.test_result("every class but split offers at least one choice",
              all(stop_copy.describe(c)["choices"] for c in stop_copy.CLASSES if c != "split"))

# --- the raw reason never leaks -------------------------------------------------------------------------
RAW = "tests/test_widget.py::test_spin FAILED at 3f9a2c1d7e5b with secret-ish detail"
for cls in stop_copy.CLASSES + ("no-such-class", ""):
    c = stop_copy.describe(cls, RAW)
    blob = json.dumps(c)
    h.test_result("%s: the raw reason is not copied" % (cls or "(empty)"),
                  "test_widget" not in blob and "3f9a2c1d7e5b" not in blob)
unknown = stop_copy.describe("no-such-class", RAW)
h.test_result("an unknown class gets the generic wording", unknown["headline"] == generic_headline)
h.test_result("describe returns fresh lists, not the shared table",
              stop_copy.describe("check")["choices"] is not stop_copy.describe("check")["choices"])

# --- recognised reason shapes ---------------------------------------------------------------------------
dep = stop_copy.describe("dependency", "issue #4 depends on #9, which is not merged yet (state: OPEN)")
h.test_result("a dependency stop names the ticket it waits on",
              dep["headline"] == "Waiting on #9" and "#9" in dep["recommended"] and "OPEN" not in json.dumps(dep))
h.test_result("waiting_on reads the issue a dependency waits on",
              stop_copy.waiting_on("issue #4 depends on #9, which is not merged yet") == 9
              and stop_copy.waiting_on("something else") is None)
h.test_result("an already-merged merge stop says so",
              stop_copy.describe("merge", "the pull request #5 for b is already merged")["headline"]
              == "Already merged")
h.test_result("tests-questions implement stop has its own headline",
              "tests" in stop_copy.describe(
                  "implement", "the implementer asked questions while editing existing tests")["headline"])
h.test_result("uncommitted-changes human stop has its own headline",
              "uncommitted" in stop_copy.describe(
                  "human", "the worktree has uncommitted changes; should they be committed? Files: a")["headline"])

# --- the wiring: inbox item, Needs you entry, flow detail -----------------------------------------------
flow = FlowDir.create("alpha", 3, "A stopped ticket", TMP / "root")
flow.set_flow_state(FlowState(stage="fix", status="stopped"))
flow.event("stop", note="fake")
(flow.path / "stop.json").write_text(json.dumps({
    "cls": "check", "reason": "tests/test_widget.py::test_spin FAILED", "stage": "fix", "evidence": None,
    "tried": [], "resume_command": "python3 -m scripts.flow3 resume 3 --repo alpha"}))
snap = reader.snapshot("alpha")
stops = [s for s in snap["stops"] if s["issue"] == 3]
h.test_result("the inbox stop item carries the wording",
              len(stops) == 1 and stops[0]["copy"]["headline"] == stop_copy.describe("check")["headline"]
              and stops[0]["reason"] == "tests/test_widget.py::test_spin FAILED")
out = needs.queue({"alpha": snap}, {}, {}, datetime.now(timezone.utc), top=3, with_entries=True)
entry = [e for e in out["entries"] if e["issue"] == 3]
h.test_result("the Needs you entry passes the wording through",
              len(entry) == 1 and entry[0]["copy"] == stops[0]["copy"])
detail = reader.flow_detail("alpha", flow.path.name)
h.test_result("the flow detail's stop carries the wording",
              (detail["stop"] or {}).get("copy", {}).get("headline") == stop_copy.describe("check")["headline"])

h.summarize_and_exit()
