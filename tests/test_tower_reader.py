#!/usr/bin/env python3
"""
Tower T02: scripts/tower/reader.py reads flow3 state for one repo, read-only (fake flow state only).

Assumed interface (the scope leaves these open; the implementation must conform to this file):

  repos() -> list[str]
      Sorted names of the directories directly under FLOW3_HOME. A name starting with '_' or 'tmp',
      the name 'slots', and plain files are skipped. A repo directory with no flows is still listed.

  snapshot(repo: str) -> dict
      Plain, JSON-serialisable data. Keys:
        "repo":        the repo name asked for
        "flows":       list of row dicts, one per flow directory of that repo (those holding state.json,
                       or a state.json that cannot be read). A readable row has at least the keys of
                       scripts.flow3.inbox.flow_row: name, repo, issue, title, stage, status, cost_usd, ...
        "questions":   scripts.flow3.inbox.collect(repo)["questions"] (each item has flow, repo, issue,
                       title, stage, since, cards (full open card dicts), markdown, note)
        "merge_gates": collect(repo)["merge_gates"] (each has flow, repo, issue, since, ...)
        "stops":       collect(repo)["stops"] (each has flow, repo, issue, since, cls, reason, ...)
        "human_steps": list of human-steps items, one per flow of that repo with steps or a waiting proposal
      An unreadable flow becomes a row IN "flows" with row["status"] == "unreadable", row["name"] the
      flow directory name, row["repo"] the repo, and row["error"] a non-empty one-line string. It never
      appears in questions, merge_gates or stops. snapshot() never raises for a bad flow directory.
      snapshot() of a repo that has no directory returns empty lists and creates nothing.
      snapshot() opens nothing for writing and creates no file or directory (this includes the
      `.run.lock` file that inbox.is_running would create in a flow directory that lacks one).

  worktree_path(flow: dict) -> str | None
      `flow` is a row from snapshot()["flows"] (it carries "repo" and "name"). Returns the "worktree"
      string recorded in that flow's state.json, or None when it is empty, absent, or the state cannot
      be read. It does not require the path to exist on disk.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-reader-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import reader  # noqa: E402

FLOW3 = TMP / "flow3"
OLD = 1_000_000_000  # 2001: any rewrite shows up as a changed mtime


def make_flow(repo: str, issue: int, title: str, stage: str, status: str, worktree: str = "") -> FlowDir:
    flow = FlowDir.create(repo, issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    if worktree:
        flow.set("worktree", worktree)
    flow.event("start", note="fake")
    return flow


def add_open_batch(flow: FlowDir, stage: str, card_ids: List[str]) -> None:
    cards = [{"id": cid, "status": "open", "question": "Which way for %s?" % cid,
              "options": [{"id": "a", "label": "Option A"}, {"id": "b", "label": "Option B"}]}
             for cid in card_ids]
    batch = {"stage": stage, "created": "2026-01-01T00:00:00+00:00", "status": "open", "cards": cards}
    (flow.path / "questions.json").write_text(json.dumps(batch))


def add_stop(flow: FlowDir) -> None:
    (flow.path / "stop.json").write_text(json.dumps({
        "cls": "check", "reason": "lint failed", "stage": "fix", "evidence": "ruff output",
        "tried": [], "resume_command": "python3 -m scripts.flow3 resume 1"}))


def names(rows: List[Dict[str, Any]]) -> List[str]:
    return sorted(str(r.get("name") or r.get("flow")) for r in rows)


def tree(root: Path) -> Dict[str, Tuple[int, int]]:
    """Every file and directory under root -> (mtime_ns, size for files, 0 for dirs)."""
    out: Dict[str, Tuple[int, int]] = {}
    for dirpath, dirnames, filenames in os.walk(str(root)):
        for n in dirnames + filenames:
            p = Path(dirpath) / n
            st = p.lstat()
            out[str(p)] = (st.st_mtime_ns, st.st_size if p.is_file() else 0)
    return out


def age_everything(root: Path) -> None:
    for p in list(root.rglob("*")) + [root]:
        os.utime(str(p), (OLD, OLD), follow_symlinks=False)


h = Harness("Tower reader")

# ---- fixtures: two repos, alpha and beta, in different states -----------------------------------
a_wait = make_flow("alpha", 1, "Alpha waiting", "plan", "waiting_human", worktree="/work/alpha-1")
add_open_batch(a_wait, "plan", ["q1", "q2"])
a_gate = make_flow("alpha", 2, "Alpha gate", "merge_gate", "merge_gate")
a_stop = make_flow("alpha", 3, "Alpha stopped", "fix", "stopped")
add_stop(a_stop)
a_run = make_flow("alpha", 4, "Alpha running", "implement", "running")
b_wait = make_flow("beta", 1, "Beta waiting", "plan", "waiting_human", worktree="/work/beta-1")
add_open_batch(b_wait, "plan", ["bq1"])
b_gate = make_flow("beta", 2, "Beta gate", "merge_gate", "merge_gate")
b_stop = make_flow("beta", 3, "Beta stopped", "fix", "stopped")
add_stop(b_stop)
# one flow already has a .run.lock (as a flow that has been run does), the others do not
(a_run.path / ".run.lock").write_text("")

# ---- repos() ------------------------------------------------------------------------------------
for junk in ("_scratch", "tmp-abc", "tmp", "slots", "_x"):
    (FLOW3 / junk).mkdir()
(FLOW3 / "stray.txt").write_text("x")
(FLOW3 / "gamma").mkdir()  # a repo directory with no flows yet

listed = reader.repos()
h.test_result("repos lists alpha, beta and the empty gamma directory", listed == ["alpha", "beta", "gamma"],
              repr(listed))
h.test_result("repos skips names starting with underscore",
              not any(r.startswith("_") for r in listed), repr(listed))
h.test_result("repos skips names starting with tmp", not any(r.startswith("tmp") for r in listed), repr(listed))
h.test_result("repos skips slots", "slots" not in listed, repr(listed))
h.test_result("repos skips plain files", "stray.txt" not in listed, repr(listed))

# ---- snapshot content ---------------------------------------------------------------------------
snap_a = reader.snapshot("alpha")
snap_b = reader.snapshot("beta")
h.test_result("snapshot is JSON-serialisable plain data", bool(json.dumps(snap_a)))
h.test_result("snapshot carries the repo name", snap_a.get("repo") == "alpha")
h.test_result("snapshot has flows, questions, merge_gates, stops and human_steps",
              all(isinstance(snap_a.get(k), list) for k in ("flows", "questions", "merge_gates", "stops", "human_steps")))
h.test_result("alpha flows are exactly its four flows", len(snap_a["flows"]) == 4 and
              all(r.get("repo") == "alpha" for r in snap_a["flows"]),
              repr(names(snap_a["flows"])))
h.test_result("flow rows carry stage and status",
              {(r["stage"], r["status"]) for r in snap_a["flows"]} ==
              {("plan", "waiting_human"), ("merge_gate", "merge_gate"), ("fix", "stopped"),
               ("implement", "running")})
h.test_result("open questions carry the full cards",
              len(snap_a["questions"]) == 1 and
              [c["id"] for c in snap_a["questions"][0]["cards"]] == ["q1", "q2"] and
              snap_a["questions"][0]["cards"][0]["options"][1]["id"] == "b")
h.test_result("one merge gate is listed", len(snap_a["merge_gates"]) == 1 and
              snap_a["merge_gates"][0]["issue"] == 2)
h.test_result("one stop is listed with its class and reason",
              len(snap_a["stops"]) == 1 and snap_a["stops"][0]["cls"] == "check" and
              snap_a["stops"][0]["reason"] == "lint failed")

# ---- acceptance 1: alpha never contains a beta flow ---------------------------------------------
beta_names = set(names(snap_b["flows"]))
h.test_result("alpha snapshot never contains a beta flow (flows)",
              not (set(names(snap_a["flows"])) & beta_names) and
              all(r.get("repo") != "beta" for r in snap_a["flows"]))
h.test_result("alpha snapshot never contains a beta flow (questions, gates, stops)",
              all(item.get("repo") == "alpha"
                  for k in ("questions", "merge_gates", "stops") for item in snap_a[k]))
h.test_result("beta snapshot holds only beta's three flows",
              len(snap_b["flows"]) == 3 and all(r.get("repo") == "beta" for r in snap_b["flows"]))
h.test_result("alpha's serialised snapshot never mentions a beta card id", "bq1" not in json.dumps(snap_a))
h.test_result("a repo with no flows has empty lists",
              reader.snapshot("gamma")["flows"] == [] and reader.snapshot("gamma")["questions"] == [])

# ---- worktree_path ------------------------------------------------------------------------------
row_wait = next(r for r in snap_a["flows"] if r["stage"] == "plan")
row_gate = next(r for r in snap_a["flows"] if r["stage"] == "merge_gate")
h.test_result("worktree_path returns the recorded worktree", reader.worktree_path(row_wait) == "/work/alpha-1",
              repr(reader.worktree_path(row_wait)))
h.test_result("worktree_path is None when the flow names none", reader.worktree_path(row_gate) is None)

# ---- acceptance 3: read-only --------------------------------------------------------------------
age_everything(FLOW3)
before = tree(FLOW3)
reader.repos()
reader.snapshot("alpha")
reader.snapshot("beta")
reader.snapshot("gamma")
reader.worktree_path(row_wait)
after = tree(FLOW3)
created = sorted(set(after) - set(before))
removed = sorted(set(before) - set(after))
changed = sorted(p for p in before if p in after and before[p] != after[p])
h.test_result("snapshot creates no file or directory under FLOW3_HOME", not created, repr(created))
h.test_result("snapshot removes nothing under FLOW3_HOME", not removed, repr(removed))
h.test_result("no file or directory under FLOW3_HOME has a changed mtime after snapshot()",
              not changed, repr(changed))
h.test_result("the aged mtimes were really in place before the call",
              all(m == OLD * 1_000_000_000 for m, _ in before.values()))

# snapshot of a repo that has no directory: nothing returned, nothing made
ghost = reader.snapshot("nosuchrepo")
h.test_result("snapshot of an unknown repo is empty", ghost["flows"] == [] and ghost["questions"] == [])
h.test_result("snapshot of an unknown repo creates no directory", not (FLOW3 / "nosuchrepo").exists())

# ---- acceptance 2: corrupt state file -----------------------------------------------------------
bad = make_flow("alpha", 5, "Alpha corrupt", "plan", "running")
(bad.path / "state.json").write_text("{ this is not json")
bad2 = make_flow("alpha", 6, "Alpha not an object", "plan", "running")
(bad2.path / "state.json").write_text("[1, 2, 3]")
age_everything(FLOW3)
before = tree(FLOW3)
try:
    snap = reader.snapshot("alpha")
    raised = ""
except Exception as exc:  # the point of the test: a bad flow must not raise
    snap, raised = {}, repr(exc)
h.test_result("a corrupt state file does not raise", not raised, raised)
if snap:
    unreadable = [r for r in snap["flows"] if r.get("status") == "unreadable"]
    h.test_result("a corrupt state file yields an unreadable row",
                  any(r.get("name") == bad.name for r in unreadable), repr(unreadable))
    h.test_result("a state.json that is not an object also yields an unreadable row",
                  any(r.get("name") == bad2.name for r in unreadable), repr(unreadable))
    h.test_result("an unreadable row names its repo and carries a one-line error",
                  all(r.get("repo") == "alpha" and isinstance(r.get("error"), str) and r["error"].strip()
                      and "\n" not in r["error"] for r in unreadable), repr(unreadable))
    good = [r for r in snap["flows"] if r.get("status") != "unreadable"]
    h.test_result("the readable flows are still all present", names(good) == names(snap_a["flows"]),
                  repr(names(good)))
    h.test_result("the questions, gate and stop are still reported",
                  len(snap["questions"]) == 1 and len(snap["merge_gates"]) == 1 and len(snap["stops"]) == 1)
    h.test_result("an unreadable flow is not in questions, gates or stops",
                  not any(i.get("flow") in (bad.name, bad2.name)
                          for k in ("questions", "merge_gates", "stops") for i in snap[k]))
    h.test_result("an unreadable row is JSON-serialisable", bool(json.dumps(snap)))
    h.test_result("beta is unaffected by alpha's corrupt flow",
                  len(reader.snapshot("beta")["flows"]) == 3)
    h.test_result("worktree_path of an unreadable row is None",
                  reader.worktree_path(unreadable[0]) is None)
else:
    for n in ("a corrupt state file yields an unreadable row", "the readable flows are still all present"):
        h.test_result(n, False, "snapshot raised")
after = tree(FLOW3)
h.test_result("reading a corrupt flow changes no file under FLOW3_HOME",
              before == after, repr(sorted(set(before) ^ set(after)) or
                                    [p for p in before if before[p] != after.get(p)]))

# ---- F25: only a running flow is probed --------------------------------------------------------
import fcntl  # noqa: E402

(a_wait.path / ".run.lock").write_text("")
probed: List[str] = []
_real_flock = fcntl.flock


def _spy_flock(fd: Any, op: int) -> None:
    probed.append(str(op))
    _real_flock(fd, op)


reader.fcntl.flock = _spy_flock  # type: ignore[attr-defined]
try:
    reader.snapshot("alpha")
    wait_probe = len(probed)
    probed.clear()
    alive_running = reader._alive(a_run, "running")
    run_probe = len(probed)
finally:
    reader.fcntl.flock = _real_flock  # type: ignore[attr-defined]
h.test_result("a snapshot flock-probes only the one running flow, not the waiting one that has a lock (F25)",
              wait_probe == 1 and reader._alive(a_wait, "waiting_human") is False, str(wait_probe))
h.test_result("a running flow is probed and reads not alive when nobody holds the lock",
              run_probe == 1 and alive_running is False, "%d %r" % (run_probe, alive_running))
held = os.open(str(a_run.path / ".run.lock"), os.O_RDWR)
try:
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    h.test_result("a running flow whose lock is held reads alive", reader._alive(a_run, "running") is True)
    h.test_result("a non-running flow reads not alive even while its lock is held",
                  reader._alive(a_run, "merge_gate") is False)
finally:
    os.close(held)
rows_by_issue = {r.get("issue"): r for r in reader.snapshot("alpha")["flows"] if r.get("status") != "unreadable"}
h.test_result("flows() reports alive False for parked flows",
              all(rows_by_issue[i].get("alive") is False for i in (1, 2, 3)), repr({i: rows_by_issue[i].get("alive") for i in rows_by_issue}))

# ---- r0-13: a flow of another repo is skipped, even when its item cannot be read -------------------
foreign = make_flow("alpha", 8, "Foreign stopped", "fix", "stopped")  # sits in alpha's folder
foreign.set("repo", "beta")  # its state.json says it belongs to beta
(foreign.path / "stop.json").write_text("{ malformed stop")
real_item_for = reader.inbox.item_for


def _broken_item_for(flow: FlowDir, row: Dict[str, Any], events: List[Dict[str, Any]]) -> Any:
    if flow.name == foreign.name:
        raise ValueError("the stop cannot be read")
    return real_item_for(flow, row, events)


reader.inbox.item_for = _broken_item_for  # type: ignore[assignment]
try:
    snap_f = reader.snapshot("alpha")
finally:
    reader.inbox.item_for = real_item_for  # type: ignore[assignment]
h.test_result("a foreign-repo flow with a bad item is not listed in this repo's snapshot (neither row nor unreadable)",
              not any(r.get("name") == foreign.name for r in snap_f["flows"])
              and not any(s.get("flow") == foreign.name for s in snap_f["stops"]),
              repr([r.get("name") for r in snap_f["flows"]]))

# -- #716: stopped items carry blocked and worktree (spec-blind round 2) -----------------------------
from scripts.tower import reader as _reader716  # noqa: E402

_blk716 = make_flow("blk716", 4, "Blocked spec", "implement", "stopped", worktree="/w/blk716")
(_blk716.path / "stop.json").write_text(json.dumps({
    "cls": "human", "reason": "blocked on a spec file", "stage": "implement", "evidence": "", "tried": [],
    "resume_command": "python3 -m scripts.flow3 resume blk716 4",
    "blocked": {"needs": "other_file", "what": "cannot edit tests/test_a.py", "said": "spec is locked",
                "files": ["tests/test_a.py", 5]}}))
_old716 = make_flow("blk716", 5, "Old stop", "implement", "stopped")
add_stop(_old716)
_snap716 = _reader716.snapshot("blk716")
_items716 = {s.get("flow"): s for s in _snap716["stops"]}
_bi716 = _items716.get(_blk716.path.name, {})
h.test_result("716-36 a stopped item carries blocked with non-string files dropped, and the worktree",
              isinstance(_bi716.get("blocked"), dict) and _bi716["blocked"].get("files") == ["tests/test_a.py"]
              and _bi716.get("worktree") == "/w/blk716", repr(_bi716)[:400])
_oi716 = _items716.get(_old716.path.name, {})
h.test_result("716-36 an old stop item carries blocked null",
              "blocked" in _oi716 and _oi716.get("blocked") is None, repr(_oi716)[:300])

# #915 §6: a stop whose blocked files were already released says so, so Tower does not offer the release again.
_rel915 = make_flow("blk716", 6, "Released stop", "implement", "stopped", worktree="/w/rel915")
(_rel915.path / "stop.json").write_text(json.dumps({
    "cls": "human", "reason": "blocked again", "stage": "implement", "evidence": "", "tried": [],
    "resume_command": "python3 -m scripts.flow3 resume blk716 6", "released": ["tests/test_a.py"],
    "blocked": {"needs": "other_file", "what": "x", "files": ["tests/test_a.py"]}}))
_items915 = {s.get("flow"): s for s in _reader716.snapshot("blk716")["stops"]}
h.test_result("#915 a stop whose blocked files were all released carries blocked.released true",
              (_items915.get(_rel915.path.name, {}).get("blocked") or {}).get("released") is True,
              repr(_items915.get(_rel915.path.name))[:400])
h.test_result("#915 a stop not yet released carries blocked.released false",
              (_items915.get(_blk716.path.name, {}).get("blocked") or {}).get("released") is False)


# -- r0-22: a stop's dirty files are split into dirty_protected (marked, never blocked) ---------------
_dirty22 = make_flow("dirtyp", 9, "Dirty stop", "implement", "stopped", worktree="/w/dirtyp")
add_stop(_dirty22)
_dirty22.set("protected", ["tests/test_*.py"])
_real_uncommitted22 = reader.record.uncommitted
reader.record.uncommitted = lambda wt: ["tests/test_a.py", "src/app.py"]  # type: ignore[assignment]
try:
    _snap22 = reader.snapshot("dirtyp")
finally:
    reader.record.uncommitted = _real_uncommitted22  # type: ignore[assignment]
_stop22 = next((s for s in _snap22["stops"] if s.get("flow") == _dirty22.path.name), {})
h.test_result("r0-22 a dirty stop lists its dirty files and marks only the protected one as dirty_protected",
              _stop22.get("dirty") == ["tests/test_a.py", "src/app.py"]
              and _stop22.get("dirty_protected") == ["tests/test_a.py"], repr(_stop22)[:400])


# -- 770: a stop's last refused resume (r1-63) reaches the stop item and flow_detail ------------------
_ref770 = make_flow("ref770", 11, "Refused stop", "implement", "stopped", worktree="/w/ref770")
(_ref770.path / "stop.json").write_text(json.dumps({
    "cls": "check", "reason": "commit refused", "stage": "implement", "evidence": "", "tried": [
        "fixer", "resume refused: first", "resume refused: second"],
    "resume_command": "python3 -m scripts.flow3 resume ref770 11"}))
_snap770 = _reader716.snapshot("ref770")
_ri770 = next((s for s in _snap770["stops"] if s.get("flow") == _ref770.path.name), {})
h.test_result("770 a stop item carries the latest 'resume refused' note as last_refusal",
              _ri770.get("last_refusal") == "resume refused: second", repr(_ri770)[:400])
h.test_result("770 a stop item carries git_in_progress",
              "git_in_progress" in _ri770, repr(_ri770)[:400])
_fd770 = _reader716.flow_detail("ref770", _ref770.path.name)
h.test_result("770 flow_detail's stop carries last_refusal and git_in_progress",
              (_fd770.get("stop") or {}).get("last_refusal") == "resume refused: second"
              and "git_in_progress" in (_fd770.get("stop") or {}), repr(_fd770.get("stop"))[:400])


h.summarize_and_exit()
