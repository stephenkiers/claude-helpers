#!/usr/bin/env python3
"""Behaviour test for `python3 -m scripts.flow3 ticket-costs`: JSON output and a rejected --since."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-ticket-costs-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402

h = Harness("flow3 cli ticket-costs")


def ev(secs: int, kind: str, **fields: Any) -> str:
    return json.dumps({"ts": "2026-01-10T00:00:%02d+00:00" % secs, "kind": kind, **fields}) + "\n"


flow = FlowDir.create("proj", 7, "ticket seven", TMP / "root")
flow.set_flow_state(FlowState(stage="done", status="done"))
(flow.path / "events.jsonl").write_text(
    ev(0, "transition", event="x", stage="", to_stage="implement", status="running")
    + ev(1, "call", role="r", label="", model="m", cost_usd=1.5)
    + ev(2, "changed_lines", at="ship", base="b", head="h", code_added=5, code_removed=1,
         test_added=2, test_removed=0, binary_files=0)
    + ev(10, "finish", stage="done"))


def run(*args: str) -> "subprocess.CompletedProcess[str]":
    return subprocess.run([sys.executable, "-m", "scripts.flow3", "ticket-costs", *args], cwd=str(ROOT),
                          env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, timeout=60)


good = run("--json")
try:
    rows = json.loads(good.stdout)
except ValueError:
    rows = None
listed = good.returncode == 0 and isinstance(rows, list) and len(rows) == 1
h.test_result("T14 --json exits 0 with a one-item list", listed, good.stdout + good.stderr)
if listed:
    row = rows[0]
    want = {"repo": "proj", "issue": 7, "title": "ticket seven", "attempts": 1, "cost_usd": 1.5,
            "active_secs": 10, "person_wait_secs": 0, "idle_secs": 0, "lines_at": "ship"}
    got = {k: row.get(k) for k in want}
    h.test_result("T14 the ticket's fields", got == want and (row.get("lines") or {}).get("code_added") == 5,
                  str(row))

bad = run("--json", "--since", "2026-13-45")
# The good run must work too, or "unknown command" would count as rejecting the date.
h.test_result("T14 invalid --since exits non-zero", good.returncode == 0 and bad.returncode != 0,
              "rc %s: %s" % (bad.returncode, bad.stdout + bad.stderr))

h.summarize_and_exit()
