#!/usr/bin/env python3
"""Tower ticket requires/related (#783): met rule, required_by, old depends_on rows, the orchestrator's
batched issue-state lookup, the snapshot fields and the add payload. Temp homes only; no network."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-requires-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for d in ("userhome", "flow3", "tower"):
    (TMP / d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import commands, orchestrator, tickets  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower requires and related")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def t(n: int) -> str:
    return "2026-12-01T00:00:%02d+00:00" % n


def q(issue: int, requires: List[int] = (), state: str = "queued") -> Dict[str, Any]:  # type: ignore[assignment]
    return {"issue": issue, "title": "", "priority": "normal", "requires": list(requires), "related": [],
            "epic": None, "added": t(issue % 60), "state": state, "source": "tower"}


def flow(issue: int, status: str) -> Dict[str, Any]:
    return {"issue": issue, "status": status, "stage": "done" if status == "done" else "plan"}


def launched(res: Dict[str, Any]) -> List[int]:
    return [tk["issue"] for tk in res["launch"]]


# ---- next_to_launch with closed issues ------------------------------------------------------------
res = tickets.next_to_launch([q(2, [1])], [], 3, closed=frozenset({1}), merged={1})
h.test_result("a requirement whose issue is closed and merged is met", launched(res) == [2], repr(res))
res = tickets.next_to_launch([q(2, [1])], [], 3, closed=frozenset({1}))
h.test_result("a requirement closed without a merge is unmet", launched(res) == [], repr(res))
res = tickets.next_to_launch([q(2, [1])], [], 3)
h.test_result("a requirement with no flow and no closed state is unmet", launched(res) == [], repr(res))
res = tickets.next_to_launch([q(2, [1])], [flow(1, "stopped")], 3, closed=frozenset({1}), merged={1})
h.test_result("a stopped flow does not block once its issue is merged",
              launched(res) == [2] and not res.get("blocked"), repr(res))
res = tickets.next_to_launch([q(3, [1, 2])], [flow(1, "done")], 3, closed=frozenset({2}), merged={2})
h.test_result("mixed: one done flow, one merged issue -> launches", launched(res) == [3], repr(res))
res = tickets.next_to_launch([q(3, [1, 2])], [flow(1, "done")], 3, closed=frozenset())
h.test_result("mixed: one merged, one open -> waits", launched(res) == [], repr(res))

# ---- requirement_status ---------------------------------------------------------------------------
st = tickets.requirement_status([1, 2, 3, 4, 5], [flow(1, "done"), flow(3, "stopped"), flow(1, "stopped")],
                                {2: "closed", 3: "open", 4: "open"}, strict=False)
h.test_result("requirement_status gives merged/closed/stopped/open/unknown in order",
              st == [{"issue": 1, "met": True, "why": "merged", "message": "#1 is merged"},
                     {"issue": 2, "met": True, "why": "closed", "message": "#2 is closed (strict check off)"},
                     {"issue": 3, "met": False, "why": "stopped", "message": "#3's flow stopped; resume or fix it"},
                     {"issue": 4, "met": False, "why": "open",
                      "message": "#4 is still open; this ticket starts once its work is merged"},
                     {"issue": 5, "met": False, "why": "unknown",
                      "message": "#5's state is not known yet; it is checked again on the next pass"}], repr(st))
st = tickets.requirement_status([3], [flow(3, "stopped")], {3: "closed"}, merged={3})
h.test_result("a merged issue is met even when its flow is stopped",
              st == [{"issue": 3, "met": True, "why": "merged", "message": "#3 is merged"}], repr(st))

# ---- required_by ----------------------------------------------------------------------------------
rb = tickets.required_by([q(2, [1]), q(3, [2]), q(4, [1, 2]), q(5, [1], state="removed"), q(6, [6])])
h.test_result("required_by: chain and fan-in, sorted, removed rows and self-references ignored",
              rb == {1: [2, 4], 2: [3, 4]}, repr(rb))

# ---- old depends_on rows --------------------------------------------------------------------------
legacy_dir = TMP / "flow3" / "legacy"
legacy_dir.mkdir()
(legacy_dir / "tickets.json").write_text(json.dumps([
    {"issue": 1, "title": "", "priority": "normal", "depends_on": [], "epic": None, "added": t(1),
     "state": "queued"},
    {"issue": 2, "title": "", "priority": "normal", "depends_on": [1], "epic": None, "added": t(2),
     "state": "queued"},
]))
rows = tickets.load("legacy")
h.test_result("an old depends_on row loads as requires with empty related and no depends_on",
              [r.get("requires") for r in rows] == [[], [1]] and all(r.get("related") == [] for r in rows)
              and not any("depends_on" in r for r in rows), repr(rows))
res = tickets.next_to_launch(rows, [], 3, closed=frozenset({1}), merged={1})
h.test_result("an old depends_on row is held and released by its requirement", 2 in launched(res), repr(res))
tickets.set_priority("legacy", 1, "high")
disk = json.loads((legacy_dir / "tickets.json").read_text())
h.test_result("the next write stores requires/related and mirrors requires into depends_on",
              all("requires" in r and "related" in r and r.get("depends_on") == r["requires"] for r in disk)
              and disk[1]["requires"] == [1], repr(disk))

# ---- add with related -----------------------------------------------------------------------------
row = tickets.add("addrel", 10, "T", requires=[8], related=[9, 11])
h.test_result("add stores requires and related", row["requires"] == [8] and row["related"] == [9, 11]
              and "depends_on" not in row, repr(row))
tickets.add("addrel", 9, "T", requires=[10])  # related is not part of the cycle check
h.test_result("a related link never counts as a cycle", tickets.load("addrel")[-1]["issue"] == 9)
try:
    tickets.add("addrel", 8, "T", requires=[10])
    cyc = None
except ValueError as exc:
    cyc = str(exc)
h.test_result("a requires cycle is refused", cyc is not None and "cycle" in cyc, repr(cyc))

# ---- commands.validate ----------------------------------------------------------------------------
ok_payloads = [{"issue": 1, "title": "T", "requires": [2], "related": [3]},
               {"issue": 1, "title": "T", "depends_on": [2]}]
bad_payloads = [{"issue": 1, "title": "T", "requires": "2"}, {"issue": 1, "title": "T", "related": [None]}]


def validates(p: Dict[str, Any]) -> bool:
    try:
        commands.validate("add", p)
        return True
    except ValueError:
        return False


h.test_result("add payload: requires/related lists and a legacy depends_on are accepted",
              all(validates(p) for p in ok_payloads))
h.test_result("add payload: a non-list or non-int requires/related is refused",
              not any(validates(p) for p in bad_payloads))


# ---- orchestrator -------------------------------------------------------------------------------
def all_merged(numbers: Any) -> Dict[str, Any]:
    """Merge evidence that finds a merge for every closed requirement it is asked about."""
    return {"merged": list(numbers), "unverified": {}}


class Gateway:
    def __init__(self, dry: bool = False) -> None:
        self.runs: List[int] = []
        self.dry = dry

    def run_detached(self, repo_root: Any, issue: int, title: str, priority: Any,
                     repo: Optional[str] = None) -> Dict[str, Any]:
        self.runs.append(issue)
        return {"argv": [], "exit": None if self.dry else 0, "stdout": "", "stderr": "", "dry_run": self.dry}


class Lookup:
    def __init__(self, states: Dict[int, str], fail: bool = False) -> None:
        self.states = states
        self.fail = fail
        self.calls: List[List[int]] = []

    def __call__(self, numbers: Any) -> Dict[int, str]:
        self.calls.append(list(numbers))
        if self.fail:
            raise RuntimeError("gh is down")
        return {n: self.states[n] for n in numbers if n in self.states}


def make_flow(repo: str, issue: int, status: str) -> FlowDir:
    f = FlowDir.create(repo, issue, "F%d" % issue, TMP / "root")
    f.set_flow_state(FlowState(stage="done" if status == "done" else "plan", status=status))
    return f


repo = "orch"
tickets.add(repo, 20, "Needs 5", requires=[5])
tickets.add(repo, 21, "Needs a merged flow", requires=[6])
make_flow(repo, 6, "done")
look = Lookup({5: "open"})
gw = Gateway()
orch = Orchestrator(repo, TMP / "root", gw, {"max_running": 5}, issue_states=look, merge_evidence=all_merged)
r1 = orch.tick(NOW)
h.test_result("open requirement blocks, merged flow releases", r1["launched"] == [21] and gw.runs == [21], repr(r1))
h.test_result("one lookup per tick, only for requirements no done flow meets", look.calls == [[5]], repr(look.calls))
saved = orchestrator.saved_issue_states(repo)
h.test_result("the lookup is saved under TOWER_HOME", saved == {5: "open"}
              and (TMP / "tower" / repo / "issue_states.json").is_file(), repr(saved))
look.states[5] = "closed"
r2 = orch.tick(NOW)
h.test_result("once the issue is closed and merged the ticket launches", r2["launched"] == [20], repr(r2))
h.test_result("still one lookup on the second tick", len(look.calls) == 2, repr(look.calls))

repo2 = "orchfail"
tickets.add(repo2, 30, "Needs 7", requires=[7])
fail = Lookup({7: "closed"}, fail=True)
gw2 = Gateway()
orch2 = Orchestrator(repo2, TMP / "root", gw2, {"max_running": 5}, issue_states=fail)
r = orch2.tick(NOW)
doc = json.loads((TMP / "tower" / repo2 / "issue_states.json").read_text())
h.test_result("a failed lookup fails closed: nothing launches", r["launched"] == [] and gw2.runs == [], repr(r))
h.test_result("a failed lookup saves the error and no states",
              doc.get("states") == {} and "gh is down" in str(doc.get("error")), repr(doc))

repo3 = "orchnone"
tickets.add(repo3, 40, "Free")
none = Lookup({})
orch3 = Orchestrator(repo3, TMP / "root", Gateway(), {"max_running": 5}, issue_states=none)
orch3.tick(NOW)
h.test_result("no lookup at all when nothing has requirements", none.calls == [], repr(none.calls))

repo4 = "orchdry"
tickets.add(repo4, 50, "Needs 8", requires=[8])
gw4 = Gateway(dry=True)
orch4 = Orchestrator(repo4, TMP / "root", gw4, {"max_running": 5}, issue_states=Lookup({8: "closed"}),
                     merge_evidence=all_merged)
r = orch4.tick(NOW)
h.test_result("dry run reports the would-be launch", r["dry_run_launches"] == [50] and r["launched"] == [], repr(r))

# ---- races during a slow lookup ------------------------------------------------------------------
class RacingLookup(Lookup):
    """A lookup during which another writer changes the registry (the lookup can take up to its timeout)."""

    def __init__(self, states: Dict[int, str], during: Any) -> None:
        super().__init__(states)
        self.during = during

    def __call__(self, numbers: Any) -> Dict[int, str]:
        self.during()
        return super().__call__(numbers)


repo5 = "orchrace"
tickets.add(repo5, 80, "Needs 9", requires=[9])
tickets.add(repo5, 81, "Needs 9 too", requires=[9])
gw5 = Gateway()
orch5 = Orchestrator(repo5, TMP / "root", gw5, {"max_running": 5}, merge_evidence=all_merged,
                     issue_states=RacingLookup({9: "closed"}, lambda: (tickets.remove(repo5, 80),
                                                                       tickets.mark_launched(repo5, 81, NOW))))
r = orch5.tick(NOW)
h.test_result("a ticket removed or launched by another writer during the lookup is not launched again",
              r["launched"] == [] and gw5.runs == [], repr((r, gw5.runs)))

repo6 = "orchrace2"
tickets.add(repo6, 82, "Free at first")
gw6 = Gateway()
orch6 = Orchestrator(repo6, TMP / "root", gw6, {"max_running": 5}, merge_evidence=all_merged,
                     issue_states=RacingLookup({}, lambda: None))
tickets.add(repo6, 83, "Needs 10", requires=[10])


def _add_requirement_to_82() -> None:
    rows = tickets.load(repo6)
    for row in rows:
        if row["issue"] == 82:
            row["requires"] = [11]  # another writer adds a requirement the lookup was not asked about
    (TMP / "flow3" / repo6 / "tickets.json").write_text(json.dumps(rows))


orch6.issue_states = RacingLookup({10: "closed"}, _add_requirement_to_82)
r = orch6.tick(NOW)
h.test_result("a requirement added during the lookup is unknown, so unmet (fail closed)",
              r["launched"] == [83] and gw6.runs == [83], repr((r, gw6.runs)))

# ---- GitHub lookup argv and timeout ----------------------------------------------------------------
import subprocess  # noqa: E402

from scripts.flow3 import provider as flow3_provider  # noqa: E402

seen: Dict[str, Any] = {}


def _fake_run(argv: List[str], **kw: Any) -> Any:
    seen["argv"], seen["timeout"] = argv, kw.get("timeout")
    out = {"data": {"repository": {"i1": {"state": "CLOSED"}}}}
    return subprocess.CompletedProcess(argv, 0, json.dumps(out).encode(), b"")


_real_run = flow3_provider.subprocess.run
flow3_provider.subprocess.run = _fake_run  # type: ignore[assignment]
try:
    got = flow3_provider.GithubProvider("2048/1234", gh_bin="gh").issue_states([1])
finally:
    flow3_provider.subprocess.run = _real_run  # type: ignore[assignment]
argv = seen.get("argv") or []
h.test_result("owner and name go in as raw strings (-f), so a numeric owner or name is not sent as an integer",
              got == {1: "closed"} and ["-f", "owner=2048"] == argv[argv.index("owner=2048") - 1:argv.index("owner=2048") + 1]
              and ["-f", "name=1234"] == argv[argv.index("name=1234") - 1:argv.index("name=1234") + 1], repr(argv))
h.test_result("the per-tick state lookup has a short timeout, so a hanging gh cannot stall the tick for minutes",
              isinstance(seen.get("timeout"), (int, float)) and seen["timeout"] <= 30, repr(seen.get("timeout")))

# ---- server snapshot and flow detail -------------------------------------------------------------
srepo = "snap"
f60 = make_flow(srepo, 60, "done")
tickets.add(srepo, 61, "Needs 60 and 62", requires=[60, 62], related=[63])
tickets.add(srepo, 64, "Needs 61", requires=[61])
make_flow(srepo, 61, "running")
app = tower_server.TowerApp(port=8787, home=TMP / "tower")
snap = app.snapshot()
by = {r["issue"]: r for r in snap["tickets"][srepo]}
h.test_result("snapshot rows carry requires with met/why from flows and the saved lookup (none saved: unknown)",
              by[61]["requires"] == [
                  {"issue": 60, "met": True, "why": "merged", "message": "#60 is merged", "queued": True, "title": "F60", "stage": "done",
                   "has_flow": True, "flow": "60-f60", "source": None, "label": None},
                  {"issue": 62, "met": False, "why": "unknown",
                   "message": "#62's state is not known yet; it is checked again on the next pass", "queued": False, "title": None, "stage": None,
                   "has_flow": False, "flow": None, "source": None,
                   "label": "requires #62, not queued"}], repr(by[61]))
h.test_result("snapshot rows carry required_by and related",
              by[61]["required_by"] == [64] and by[61]["related"] == [63] and by[64]["required_by"] == [], repr(by))
h.test_result("the stored registry is not changed by the snapshot",
              [r["requires"] for r in tickets.load(srepo) if r["issue"] == 61] == [[60, 62]])
(TMP / "tower" / srepo).mkdir(exist_ok=True)
(TMP / "tower" / srepo / "issue_states.json").write_text(json.dumps({"states": {"62": "closed"}, "error": None,
                                                                       "merged": [62]}))
snap = app.snapshot()
by = {r["issue"]: r for r in snap["tickets"][srepo]}
h.test_result("the snapshot reads the saved lookup", by[61]["requires"][1] == {
    "issue": 62, "met": True, "why": "merged", "message": "#62 is merged", "queued": False, "title": None, "stage": None,
    "has_flow": False, "flow": None, "source": None, "label": None},
              repr(by[61]))
flow61 = FlowDir.find(srepo, 61)
assert flow61 is not None
detail = app._flow({"repo": [srepo], "flow": [flow61.path.name]})
h.test_result("flow detail carries requires, required_by and related",
              [x["met"] for x in detail["requires"]] == [True, True] and detail["required_by"] == [64]
              and detail["related"] == [63], repr({k: detail.get(k) for k in ("requires", "required_by", "related")}))
detail60 = app._flow({"repo": [srepo], "flow": [f60.path.name]})  # its row is the flow3 one FlowDir.create wrote
h.test_result("flow detail of a required issue lists who requires it",
              detail60["requires"] == [] and detail60["required_by"] == [61] and detail60["related"] == [], repr(detail60))
nrepo = "norow"
fnr = make_flow(nrepo, 70, "running")
(TMP / "flow3" / nrepo / "tickets.json").write_text("[]")
detail70 = app._flow({"repo": [nrepo], "flow": [fnr.path.name]})
h.test_result("flow detail with no ticket row has empty lists",
              detail70["requires"] == [] and detail70["required_by"] == [] and detail70["related"] == [], repr(detail70))

h.summarize_and_exit()
