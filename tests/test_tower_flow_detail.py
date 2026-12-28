#!/usr/bin/env python3
"""Tower flow detail: GET /api/flow and GET /api/flow-log, driven through TowerApp.handle (no socket).

Covers the detail shape (stages, journal newest first, calls, checks with log names, heals, stops,
questions), tolerance (partial last events line, missing files), path refusal for check logs
(traversal, absolute, symlink escape, non-log names), the unreadable and missing flow errors, auth, and
that reading creates nothing under FLOW3_HOME.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-flow-detail-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import inbox, record, stop_card, stop_copy  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402
from scripts.tower import reader, tickets  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

FLOW3 = TMP / "flow3"
PORT = 8791
h = Harness("Tower flow detail")


def ev(ts: str, kind: str, **fields: Any) -> str:
    return json.dumps(dict(fields, ts="2026-12-04T%s+00:00" % ts, kind=kind))


flow = FlowDir.create("alpha", 7, "Alpha seven", TMP / "root")
flow.set_flow_state(FlowState(stage="implement", status="stopped"))
flow.set("worktree", str(TMP / "wt-missing"))
flow.set("branch", "flow3/7-alpha-seven")
flow.set("pr", "https://example.com/alpha/pull/3")
checks = flow.path / "checks"
checks.mkdir(exist_ok=True)
(checks / "001-fast-aaaa.log").write_text("line1\nFAILED test_x\n")
(checks / "002-big-bbbb.log").write_text("x" * (reader.MAX_LOG_BYTES + 100) + "TAIL")
secret = TMP / "secret.log"
secret.write_text("top secret")
os.symlink(str(secret), str(checks / "003-link-cccc.log"))
(checks / "notes.txt").write_text("not a log")
(flow.path / "events.jsonl").write_text("\n".join([
    ev("01:00:00", "stage_start", stage="worktree"),
    ev("01:00:10", "stage_end", stage="worktree", outcome="done"),
    ev("01:00:10", "stage_start", stage="implement"),
    ev("01:05:00", "call", role="implementer", label="u1", model="sonnet", cost_usd=0.5, duration_ms=12000,
       num_turns=4, ok=True),
    ev("01:06:00", "call", role="implementer", label="u2", model="haiku", cost_usd=0.25, duration_ms=3000,
       num_turns=1, ok=False),
    ev("01:07:00", "check-wait", mode="fast", position=2, limit=1),
    ev("01:09:00", "check", mode="fast", ok=False, exit_code=1, timed_out=False,
       output=str(checks / "001-fast-aaaa.log")),
    ev("01:09:30", "check", mode="fast", ok=True, exit_code=0, timed_out=False, duration_secs=42,
       output="/elsewhere/../etc/passwd"),
    ev("01:10:00", "heal", cls="unit-shortfall", action="retry on sonnet", model="sonnet", committed="abc123"),
    ev("01:11:00", "stop", cls="conflict", reason="check fails", stage="implement"),
    '{"ts": "2026-12-04T01:12:00+00:00", "kind": "ca',  # partial last line, as a crash mid-write leaves it
]) + "\n")
(flow.path / "journal.md").write_text(
    "## 2026-12-04T01:00:10+00:00\n\nWorktree ready.\n\n## 2026-12-04T01:11:00+00:00\n\nStopped at implement.\n")
(flow.path / "questions.json").write_text(json.dumps({"stage": "plan", "status": "open", "cards": [
    {"id": "q1", "status": "open", "kind": "risk", "decision": "Pick one?"},
    {"id": "q2", "status": "answered", "kind": "risk", "decision": "Done?"}]}))
(FLOW3 / "alpha" / "decisions.jsonl").write_text(
    json.dumps({"ts": "2026-12-04T00:30:00+00:00", "flow": flow.name, "id": "q0", "stage": "plan",
                "question": "Old?", "answer": "yes", "source": "human"}) + "\n"
    + json.dumps({"flow": "other", "id": "qx", "question": "no", "answer": "no"}) + "\n")
tickets.add("alpha", 7, title="Alpha seven", priority="high")
tickets.add("alpha", 900, title="E1", requires=[7], kind="epic")

bare = FlowDir.create("alpha", 8, "Bare", TMP / "root")  # no events, journal, questions or checks
bare.set_flow_state(FlowState(stage="plan", status="running"))
broken = FlowDir.create("alpha", 9, "Broken", TMP / "root")
(broken.path / "state.json").write_text("{not json")

# #1420: a stop with its own card, and one whose card is damaged
CARD = stop_card.compose("dependency", {"cls": "dependency", "reason": "this ticket depends on #7", "issue": 10,
                                        "title": "Carded", "dependency": 7})
DAMAGED = dict(CARD, headline="x" * 500)
stops: Dict[int, FlowDir] = {}
for number, doc in ((10, CARD), (11, DAMAGED)):
    stops[number] = FlowDir.create("alpha", number, "Carded", TMP / "root")
    halt = make_stop("dependency", "this ticket depends on #7", "plan", "resume")
    stops[number].set_flow_state(FlowState(stage="plan", status="stopped", stop=halt))
    record.write_stop(stops[number], halt)
    record.attach_stop_card(stops[number], halt, doc)
by_issue = {i["issue"]: i for i in inbox.collect("alpha")["stops"]}  # here: its lock probe writes files


def snapshot_files() -> Dict[str, Tuple[int, int]]:
    return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in FLOW3.rglob("*") if p.is_file()}


BEFORE = snapshot_files()
BEFORE_DIRS = {str(p) for p in FLOW3.rglob("*") if p.is_dir()}
app = tower_server.TowerApp(PORT, dist_dir=TMP / "dist")
GOOD = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}


def get(path: str, headers: Optional[Dict[str, str]] = None) -> Tuple[int, Any]:
    s, _, d = app.handle("GET", path, GOOD if headers is None else headers, b"")
    return s, json.loads(d.decode())


def url(endpoint: str, **q: str) -> str:
    from urllib.parse import urlencode
    return "/api/%s?%s" % (endpoint, urlencode(q))


s, d = get(url("flow", repo="alpha", flow=flow.name))
h.test_result("detail 200", s == 200 and d["issue"] == 7, "%s %s" % (s, str(d)[:200]))
h.test_result("header fields", d["priority"] == 65 and d["epic"] == "#900 E1" and d["status"] == "stopped"
              and d["branch"] == "flow3/7-alpha-seven" and d["pr"].endswith("/pull/3"), str(d)[:300])
h.test_result("cost totals the calls", abs(d["cost_usd"] - 0.75) < 1e-9, str(d["cost_usd"]))
h.test_result("total_secs from created to last event", d["total_secs"] != 0 or d["created"] == "", str(d["total_secs"]))
st = {x["stage"]: x for x in d["stages"]}
h.test_result("stages: duration, outcome and cost", st["worktree"]["duration_secs"] == 10.0
              and st["worktree"]["outcome"] == "done" and st["implement"]["end"] is None
              and abs(st["implement"]["cost_usd"] - 0.75) < 1e-9 and st["implement"]["calls"] == 2, str(d["stages"]))
h.test_result("journal newest first", [j["text"] for j in d["journal"]] == ["Stopped at implement.", "Worktree ready."],
              str(d["journal"]))
h.test_result("calls carry stage, model, turns, ok", d["calls"][0]["stage"] == "implement"
              and d["calls"][0]["duration_secs"] == 12.0 and d["calls"][0]["turns"] == 4
              and d["calls"][1]["ok"] is False and d["calls"][1]["model"] == "haiku", str(d["calls"]))
c0, c1 = d["checks"]
h.test_result("check row: mode, fail, log name, queue wait, estimated duration",
              c0["mode"] == "fast" and c0["ok"] is False and c0["log"] == "001-fast-aaaa.log"
              and c0["waited"]["position"] == 2 and c0["duration_secs"] == 120.0 and c0["duration_estimated"],
              str(c0))
h.test_result("check row: given duration, hostile output path gives no log", c1["duration_secs"] == 42.0
              and not c1["duration_estimated"] and c1["log"] is None, str(c1))
h.test_result("check-wait listed", len(d["waits"]) == 1 and d["waits"][0]["limit"] == 1, str(d["waits"]))
h.test_result("heal and stop rows", d["heals"][0]["cause"] == "unit-shortfall" and d["heals"][0]["commit"] == "abc123"
              and d["stops"][0]["cls"] == "conflict" and d["stops"][0]["reason"] == "check fails", str(d["heals"]))
h.test_result("only open cards are open questions; past answers come from decisions",
              [q["id"] for q in d["open_questions"]] == ["q1"]
              and [q["id"] for q in d["answered_questions"]] == ["q0"] and d["answered_questions"][0]["answer"] == "yes",
              str(d["open_questions"]) + str(d["answered_questions"]))
h.test_result("head is null for a missing worktree", d["head"] is None, str(d["head"]))

s, d = get(url("flow", repo="alpha", flow=bare.name))
h.test_result("a flow with no events or journal reads as empty", s == 200 and d["stages"] == [] and d["journal"] == []
              and d["calls"] == [] and d["checks"] == [] and d["open_questions"] == [] and d["total_secs"] == 0.0,
              "%s %s" % (s, str(d)[:200]))

s, d = get(url("flow", repo="alpha", flow=broken.name))
h.test_result("unreadable state.json -> 422 one-line error", s == 422 and "unreadable" in d["error"], "%s %s" % (s, d))
s, d = get(url("flow", repo="alpha", flow="nope-flow"))
h.test_result("unknown flow -> 404", s == 404, "%s %s" % (s, d))
for bad in ("..", "../alpha", "a/b", "/etc", ".hidden", "x" * 300):
    s, d = get(url("flow", repo="alpha", flow=bad))
    h.test_result("bad flow name %r -> 4xx" % bad[:12], s in (400, 404), str(s))
s, d = get(url("flow", repo="nosuchrepo", flow=flow.name))
h.test_result("unknown repo -> 400", s == 400, str(s))
s, d = get("/api/flow?repo=alpha")
h.test_result("missing flow param -> 400", s == 400, str(s))
s, d = get(url("flow", repo="alpha", flow=flow.name), {"Host": "127.0.0.1:%d" % PORT})
h.test_result("detail without token -> 401", s == 401, str(s))
s, d = get(url("flow", repo="alpha", flow=flow.name), dict(GOOD, Host="evil.example"))
h.test_result("detail with a foreign Host -> 403", s == 403, str(s))
s, _, _ = app.handle("POST", url("flow", repo="alpha", flow=flow.name), GOOD, b"{}")
h.test_result("POST to detail -> 405", s == 405, str(s))

# ---- logs -------------------------------------------------------------------------------------
s, d = get(url("flow-log", repo="alpha", flow=flow.name, name="001-fast-aaaa.log"))
h.test_result("log served", s == 200 and "FAILED test_x" in d["text"] and not d["truncated"], "%s %s" % (s, str(d)[:100]))
s, d = get(url("flow-log", repo="alpha", flow=flow.name, name="002-big-bbbb.log"))
h.test_result("big log is cut to its tail", s == 200 and d["truncated"] and d["text"].endswith("TAIL")
              and len(d["text"]) <= reader.MAX_LOG_BYTES, "%s %d" % (s, len(d.get("text", ""))))
refused = ["../state.json", "..%2Fstate.json", "%2e%2e%2fstate.json", "/etc/passwd", str(secret), "checks/001-fast-aaaa.log",
           "003-link-cccc.log", "notes.txt", "state.json", "..", ".", "001-fast-aaaa.log/", "001-fast-aaaa.log\x00.log",
           "nope.log", "..\\state.json"]
for name in refused:
    s, d = get(url("flow-log", repo="alpha", flow=flow.name, name=name))
    h.test_result("log %r refused" % name, s in (400, 404) and "text" not in d, "%s %s" % (s, str(d)[:80]))
s, d = get("/api/flow-log?repo=alpha&flow=%s&name=%%2e%%2e%%2fstate.json" % flow.name)
h.test_result("percent-encoded traversal refused", s in (400, 404) and "text" not in d, str(s))
other = get(url("flow-log", repo="alpha", flow=bare.name, name="001-fast-aaaa.log"))
h.test_result("another flow's log name is not served", other[0] == 404, str(other[0]))
s, d = get(url("flow-log", repo="alpha", flow="../beta", name="001-fast-aaaa.log"))
h.test_result("traversal in flow refused for logs", s in (400, 404), str(s))

_, d = get(url("flow", repo="alpha", flow=stops[10].name))
h.test_result("1420 the flow page and the inbox show the same card",
              d["stop"]["card"] == CARD["card"] == by_issue[10]["card"]
              and d["stop"]["copy"]["headline"] == CARD["headline"], str(d.get("stop")))
_, d = get(url("flow", repo="alpha", flow=stops[11].name))
h.test_result("1420 a damaged card falls back to the class wording",
              d["stop"]["card"] is None and by_issue[11]["card"] is None
              and d["stop"]["copy"]["headline"] == stop_copy.describe("dependency", "this ticket depends on #7")[
                  "headline"], str(d.get("stop")))

h.test_result("reading changed nothing under FLOW3_HOME",
              snapshot_files() == BEFORE and {str(p) for p in FLOW3.rglob("*") if p.is_dir()} == BEFORE_DIRS)
h.summarize_and_exit()
