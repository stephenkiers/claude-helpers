#!/usr/bin/env python3
"""scripts/flow3/tickets.py: a finished split parent becomes the epic of its parts."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-split-epic-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, StopInfo  # noqa: E402

h = Harness("flow3 split parent as epic")


def stopped(cls: str) -> FlowState:
    stop = StopInfo(cls=cls, reason="r", stage="plan", evidence=None, tried=(), resume_command="resume")
    return FlowState(stage="plan", status="stopped", stop=stop)


def split_flow(repo: str, issue: int, cls: str = "split", title: str = "mmm") -> FlowDir:
    flow = FlowDir.create(repo, issue, title, TMP)
    flow.set_flow_state(stopped(cls))
    return flow


def row(repo: str, issue: int):
    return next((r for r in tickets.load(repo) if r["issue"] == issue), None)


def raw(repo: str):
    path = tickets.registry_path(repo)
    return path.read_bytes() if path.exists() else None


def error_of(fn):
    try:
        fn()
    except ValueError as exc:
        return str(exc)
    return None


# --- T2: an epic add works on a finished split, whatever row the parent has ---
for case in ("tower", "flow3", "none"):
    repo = "add-" + case
    if case == "tower":
        tickets.add(repo, 10, "Parent", requires=[1], related=[2])
        tickets.mark_launched(repo, 10, datetime(2026, 1, 1, tzinfo=timezone.utc))
    elif case == "flow3":
        tickets.ensure(repo, 10, "Parent", state="launched", source="flow3", requires=[1], related=[2])
    split_flow(repo, 10)
    if case == "none":
        tickets.registry_path(repo).unlink()
    err = error_of(lambda: tickets.add(repo, 10, "Parent", requires=[3], related=[4], kind="epic"))
    got = row(repo, 10) or {}
    old = case != "none"
    h.test_result(
        "epic add on a finished split, %s row" % case,
        err is None and (got.get("kind"), got.get("source"), got.get("state")) == ("epic", "tower", "queued")
        and sorted(got["requires"]) == ([1, 3] if old else [3])
        and sorted(got["related"]) == ([2, 4] if old else [4]),
        "error=%s row=%s" % (err, got),
    )

    # --- T4: a later flow3 record does not undo the epic ---
    tickets.ensure(repo, 10, "Parent", state="launched", source="flow3")
    after = row(repo, 10) or {}
    h.test_result(
        "flow3 launched leaves an epic alone, %s row" % case,
        (after.get("kind"), after.get("state"), after.get("source")) == ("epic", "queued", "tower"),
        str(after),
    )

# --- T3: any live flow other than a finished split still refuses the epic ---
for name, cls, other in (("environment stop", "environment", None), ("human stop", "human", None),
                         ("running flow sorting first", "split", "10-aaa"),
                         ("running flow sorting last", "split", "10-zzz")):
    repo = "refuse-" + name.replace(" ", "-")
    flow = split_flow(repo, 10, cls)
    if other:
        copy = flow.path.parent / other
        shutil.copytree(flow.path, copy)
        FlowDir(copy).set_flow_state(FlowState(stage="plan", status="running"))
    before = raw(repo)
    err = error_of(lambda: tickets.add(repo, 10, "Parent", requires=[3], kind="epic"))
    h.test_result("epic add refused: " + name,
                  err == "issue 10 has a running flow and cannot be an epic" and raw(repo) == before,
                  "error=%s" % err)


def part(issue: int, *requires: int) -> dict:
    return {"issue": issue, "title": "Part %d" % issue, "requires": list(requires)}


# --- T5: convert_split queues the parts and makes the parent their epic ---
split_flow("conv", 100)
tickets.add("conv", 103, "Queued already", requires=[1])
tickets.add("conv", 104, "Removed", requires=[2])
tickets.remove("conv", 104)
tickets.add("conv", 105, "Finished")
tickets.set_state("conv", 105, "done")
done_before = row("conv", 105)
parts = [part(101), part(102, 101), part(103, 101), part(104, 102)]
children = [101, 102, 103, 104, 105, 106]


def convert():
    return tickets.convert_split("conv", 100, "Parent", parts, children=children,
                                 now="2026-01-01T00:00:00+00:00")


parent = convert()
rows = {r["issue"]: r for r in tickets.load("conv")}
h.test_result(
    "convert_split makes the parent a queued epic requiring every child",
    parent == rows[100] and (parent["kind"], parent["state"], parent["source"]) == ("epic", "queued", "tower")
    and sorted(parent["requires"]) == children and 106 not in rows,
    str(rows),
)
h.test_result(
    "convert_split queues new parts with their requires",
    all((rows[n]["state"], rows[n]["source"]) == ("queued", "tower") for n in (101, 102))
    and rows[101]["requires"] == [] and rows[102]["requires"] == [101],
    str(rows),
)
h.test_result(
    "convert_split: queued part gains requires, removed is queued afresh, done is untouched",
    rows[103]["state"] == "queued" and sorted(rows[103]["requires"]) == [1, 101]
    and rows[104]["state"] == "queued" and rows[104]["requires"] == [102]
    and rows[105] == done_before,
    str(rows),
)
before = raw("conv")
convert()
h.test_result("a second identical convert_split changes nothing", raw("conv") == before)

# name, parent flow (None: no flow), parent row state, parts
for name, flow_state, row_state, bad_parts in (
    ("a cycle between parts", stopped("split"), None, [part(201, 202), part(202, 201)]),
    ("a part requiring the parent", stopped("split"), None, [part(201, 200)]),
    ("a done parent row", stopped("split"), "done", [part(201)]),
    ("a running parent", FlowState(), None, [part(201)]),
    ("an environment stop", stopped("environment"), None, [part(201)]),
    ("a done flow", FlowState(stage="done", status="done"), None, [part(201)]),
    ("no flow", None, None, [part(201)]),
):
    repo = "bad-" + name.replace(" ", "-")
    tickets.add(repo, 9, "Unrelated")
    if flow_state is not None:
        FlowDir.create(repo, 200, "Parent", TMP).set_flow_state(flow_state)
    if row_state:
        tickets.set_state(repo, 200, row_state)
    before = raw(repo)
    err = error_of(lambda: tickets.convert_split(
        repo, 200, "Parent", bad_parts, children=[p["issue"] for p in bad_parts]))
    h.test_result("convert_split refuses %s and writes nothing" % name,
                  err is not None and raw(repo) == before, "error=%s" % err)

# --- T6: every child closed ---
split_flow("closed", 300)
parent = tickets.convert_split("closed", 300, "Parent", [], children=[301, 302])
h.test_result(
    "convert_split with only closed children queues just the parent epic",
    (parent["kind"], parent["state"]) == ("epic", "queued") and sorted(parent["requires"]) == [301, 302]
    and [r["issue"] for r in tickets.load("closed")] == [300],
    str(tickets.load("closed")),
)

# --- r0-3: an epic add on a finished split refuses a done flow3 or backfill row, and writes nothing ---
for source in ("flow3", "backfill"):
    repo = "done-" + source
    split_flow(repo, 10)  # first: creating a flow marks an existing row launched
    tickets.ensure(repo, 10, "Parent", state="done", source=source, requires=[1])
    before = raw(repo)
    err = error_of(lambda: tickets.add(repo, 10, "Parent", requires=[3], kind="epic"))
    h.test_result("epic add refused on a done %s row of a finished split" % source,
                  err == "issue 10 is already done" and raw(repo) == before, "error=%s" % err)

# --- r0-10: convert_split on a ready_to_close parent ---
split_flow("rtc", 100)
tickets.add("rtc", 100, "Parent", requires=[1, 2], kind="epic")
tickets.set_state("rtc", 100, "ready_to_close")
tickets.convert_split("rtc", 100, "Parent", [part(3)], children=[1, 2, 3])
got = row("rtc", 100)
h.test_result("convert_split with new unmet parts demotes a ready_to_close parent to queued",
              got["state"] == "queued" and sorted(got["requires"]) == [1, 2, 3], str(got))

split_flow("rtc-same", 100)
tickets.add("rtc-same", 100, "Parent", requires=[1, 2], kind="epic")
tickets.set_state("rtc-same", 100, "ready_to_close")
tickets.convert_split("rtc-same", 100, "Parent", [], children=[1, 2])
got = row("rtc-same", 100)
h.test_result("convert_split with unchanged requires keeps a ready_to_close parent",
              got["state"] == "ready_to_close" and sorted(got["requires"]) == [1, 2], str(got))

# --- r0-14 / r0-22: a loop among unrelated tickets does not refuse Start on another parent ---
split_flow("loop", 100)
tickets.add("loop", 5, "Five")
tickets.add("loop", 6, "Six", requires=[5])
unrelated = tickets.load("loop")
next(r for r in unrelated if r["issue"] == 5)["requires"] = [6]
tickets._save("loop", unrelated)  # an existing loop 5 <-> 6, written past the add-time check
err = error_of(lambda: tickets.convert_split("loop", 100, "Parent", [part(101)], children=[101]))
h.test_result("an unrelated existing loop does not refuse convert_split",
              err is None and row("loop", 100) is not None and row("loop", 100)["kind"] == "epic",
              "error=%s" % err)

# A loop through the parent is still refused, and nothing is written.
split_flow("loop-parent", 100)
tickets.add("loop-parent", 101, "Part", requires=[])
before = raw("loop-parent")
err = error_of(lambda: tickets.convert_split("loop-parent", 100, "Parent", [part(101, 100)], children=[101]))
h.test_result("a loop through the parent is refused with nothing written",
              err is not None and raw("loop-parent") == before, "error=%s" % err)

h.summarize_and_exit()
