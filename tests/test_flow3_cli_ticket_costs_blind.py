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


# A second home with two repos. r1#1 finishes first (2026-01-20) with few lines; r2#2 finishes later (2026-02-10)
# with many lines, so the default lines order and the date order are opposite.
HOME2 = TMP / "home2"


def ev_at(ts: str, kind: str, **fields: Any) -> str:
    return json.dumps({"ts": ts + "+00:00", "kind": kind, **fields}) + "\n"


def make_flow(repo: str, issue: int, finished: str, code_added: int) -> None:
    saved = os.environ["FLOW3_HOME"]
    os.environ["FLOW3_HOME"] = str(HOME2)
    try:
        made = FlowDir.create(repo, issue, "ticket %d" % issue, TMP / "root")
    finally:
        os.environ["FLOW3_HOME"] = saved
    made.set_flow_state(FlowState(stage="done", status="done"))
    (made.path / "events.jsonl").write_text(
        ev_at(finished.split("T")[0] + "T09:00:00", "transition", event="x", stage="", to_stage="implement",
              status="running")
        + ev_at(finished.split("T")[0] + "T09:30:00", "changed_lines", at="ship", base="b", head="h",
                code_added=code_added, code_removed=0, test_added=0, test_removed=0, binary_files=0)
        + ev_at(finished, "finish", stage="done"))


make_flow("r1", 1, "2026-01-20T10:00:00", 1)
make_flow("r2", 2, "2026-02-10T10:00:00", 100)


def run_in(*args: str) -> "subprocess.CompletedProcess[str]":
    env = dict(os.environ)
    env["FLOW3_HOME"] = str(HOME2)
    return subprocess.run([sys.executable, "-m", "scripts.flow3", "ticket-costs", *args], cwd=str(ROOT),
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, timeout=60)


since_run = run_in("--since", "2026-1-5")
h.test_result("T15 --since 2026-1-5 (unpadded) still lists a ticket finished on 2026-02-10",
              since_run.returncode == 0 and "r2#2" in since_run.stdout, since_run.stdout + since_run.stderr)

lines_run = run_in()
date_run = run_in("--sort", "date")
ok_runs = lines_run.returncode == 0 and date_run.returncode == 0
lines_order = [lines_run.stdout.find(ref) for ref in ("r2#2", "r1#1")]
date_order = [date_run.stdout.find(ref) for ref in ("r1#1", "r2#2")]
h.test_result("T15 --sort date orders by finish date, unlike the default lines order",
              ok_runs and all(i >= 0 for i in lines_order + date_order)
              and lines_order[0] < lines_order[1] and date_order[0] < date_order[1],
              "lines:\n%s\ndate:\n%s" % (lines_run.stdout, date_run.stdout))

repo_run = run_in("--repo", "r1")
h.test_result("T15 --repo R1 lists only R1's ticket",
              repo_run.returncode == 0 and "r1#1" in repo_run.stdout and "r2#2" not in repo_run.stdout,
              repo_run.stdout + repo_run.stderr)

h.summarize_and_exit()
