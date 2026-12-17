#!/usr/bin/env python3
"""The Needs You score in the flow3 inbox (#1130): last_answer pairing, section order by score.order_key,
hidden repos, and the quick-return bonus end to end through the real human-answer writers (fake stages)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-inbox-score-")).resolve()
HOME_A = TMP / "home-a"  # hand-built flows (19, 20, 21, 27, 28)
HOME_B = TMP / "home-b"  # flows driven through the CLI with fake stages (26a, 26b)
os.environ["FLOW3_HOME"] = str(HOME_A)
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "tower").mkdir()
PLAN = TMP / "fake-plan.json"
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import cli, inbox, questions, repoconfig, score  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402
from scripts.tower import needs, reader  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

STAGES = flow3_fake_stages.REGISTRY
NOW = datetime(2026, 3, 10, 15, 0, 0, tzinfo=timezone.utc)
CREATED = "2026-03-01T00:00:00+00:00"

h = Harness("Flow v3 inbox score (#1130)")


def same(label, got, want):
    h.test_result(label, got == want, "got %r, want %r" % (got, want))


def ts(day, hour, minute=0, second=0):
    return "2026-03-%02dT%02d:%02d:%02d+00:00" % (day, hour, minute, second)


def ev(at, kind, **fields):
    return dict({"ts": at, "kind": kind}, **fields)


def make_flow(repo, name, issue, stage, status, events):
    path = HOME_A / repo / name
    path.mkdir(parents=True)
    doc = {"version": 1, "repo": repo, "issue": issue, "title": "Ticket %d" % issue, "created": CREATED,
           "flow": {"stage": stage, "status": status, "review_round": 0, "sendbacks": 0, "stop": None},
           "data": {}}
    (path / "state.json").write_text(json.dumps(doc))
    (path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return path


def card(cid):
    return {"id": cid, "status": "open", "kind": "behaviour", "decision": "Decide %s?" % cid,
            "why": "It came up.", "recommended": "a", "reversible": True,
            "options": [{"id": "a", "label": "A", "consequence": "does a"},
                        {"id": "b", "label": "B", "consequence": "does b"}],
            "answer": None}


def write_batch(path, created, ncards=1):
    batch = {"stage": "plan", "status": "open", "created": created,
             "cards": [card("q%d" % i) for i in range(ncards)]}
    (path / "questions.json").write_text(json.dumps(batch))


def write_stop(path, stage="implement", cls="runner"):
    (path / "stop.json").write_text(json.dumps({
        "cls": cls, "reason": "the call failed", "stage": stage, "evidence": "exit 1", "tried": [],
        "resume_command": "python3 -m scripts.flow3 resume x 1"}))


def by_flow(data):
    return {i["flow"]: i for key in ("questions", "merge_gates", "stops") for i in data[key]}


# ==== 19: a question batch pairs with the latest human_answer at or before its `created` ===================
T = ts(10, 12)
p = make_flow("pair", "1-q-five", 1, "plan", "waiting_human", [
    ev(ts(10, 11, 55), "human_answer", via="reply"),
    ev(ts(10, 12), "park"),
    ev(ts(10, 12, 1), "human_answer", via="reply"),
])
write_batch(p, T)
p = make_flow("pair", "2-q-exact", 2, "plan", "waiting_human", [
    ev(ts(10, 11, 30), "human_answer", via="reply"),
    ev(T, "human_answer", via="reply"),
    ev(ts(10, 12, 0, 30), "human_answer", via="resume"),
])
write_batch(p, T)
p = make_flow("pair", "3-q-exact-z", 3, "plan", "waiting_human", [
    ev("2026-03-10T12:00:00Z", "human_answer", via="reply"),
])
write_batch(p, T)

# ==== 20: a merge gate pairs with its last merge_gate event, a stop with its last stop event ==============
make_flow("pair", "4-gate", 4, "merge", "merge_gate", [
    ev(ts(10, 10), "merge_gate"),
    ev(ts(10, 10, 30), "human_answer", via="send_back"),
    ev(ts(10, 11), "merge_gate"),
    ev(ts(10, 11, 30), "human_answer", via="merge"),
])
p = make_flow("pair", "5-stop", 5, "implement", "stopped", [
    ev(ts(10, 10), "stop"),
    ev(ts(10, 10, 20), "human_answer", via="resume"),
    ev(ts(10, 11), "stop"),
    ev(ts(10, 11, 10), "human_answer", via="resume"),
])
write_stop(p)

# ==== 21: no batch, no gate event, no stop event, dead driver: last_answer is "" ===========================
make_flow("pair", "6-q-no-batch", 6, "plan", "waiting_human", [
    ev(ts(10, 9), "human_answer", via="reply"),
    ev(ts(10, 10), "park"),
])
make_flow("pair", "7-gate-no-event", 7, "merge", "merge_gate", [
    ev(ts(10, 9), "human_answer", via="send_back"),
    ev(ts(10, 10), "note"),
])
p = make_flow("pair", "8-stop-no-event", 8, "implement", "stopped", [
    ev(ts(10, 9), "human_answer", via="resume"),
    ev(ts(10, 10), "note"),
])
write_stop(p)
make_flow("pair", "9-dead-driver", 9, "implement", "running", [
    ev(ts(10, 9), "human_answer", via="resume"),
    ev(ts(10, 10), "call", cost_usd=0.0),
])

pair = inbox.collect("pair", now=NOW)
items = by_flow(pair)

h.test_result("19 every pair flow has an inbox item", sorted(items) == sorted(
    ["1-q-five", "2-q-exact", "3-q-exact-z", "4-gate", "5-stop", "6-q-no-batch", "7-gate-no-event",
     "8-stop-no-event", "9-dead-driver"]), repr(sorted(items)))
q5 = items.get("1-q-five", {})
same("19 a batch created at T pairs with the answer at T-5min, not the one at T+1min",
     (q5.get("since"), q5.get("last_answer")), (T, ts(10, 11, 55)))
same("19 the T-5min answer gives quick_return round(30*(1-log10 5)) = 9",
     q5.get("score_parts", {}).get("quick_return"), 9)
same("19 a question item carries answered_at ('' while cards are open)", q5.get("answered_at"), "")
qx = items.get("2-q-exact", {})
same("19 a human_answer exactly at T counts (the latest at or before T)", qx.get("last_answer"), T)
same("19 an answer exactly at T gives the full quick_return 30", qx.get("score_parts", {}).get("quick_return"), 30)
same("19 times are compared parsed: a Z answer at T counts and is returned as written",
     items.get("3-q-exact-z", {}).get("last_answer"), "2026-03-10T12:00:00Z")
same("19 last_human_answer directly: latest at or before `at`",
     inbox.last_human_answer([ev(ts(10, 11, 55), "human_answer"), ev(ts(10, 12, 1), "human_answer"),
                              ev(ts(10, 11, 59), "note")], T), ts(10, 11, 55))
same("19 last_human_answer with an unparseable `at` is ''",
     inbox.last_human_answer([ev(ts(10, 11), "human_answer")], "not a time"), "")

gate = items.get("4-gate", {})
same("20 a merge gate pairs with its last merge_gate event (since and last_answer)",
     (gate.get("since"), gate.get("last_answer")), (ts(10, 11), ts(10, 10, 30)))
stop = items.get("5-stop", {})
same("20 a stop pairs with its last stop event (since and last_answer)",
     (stop.get("since"), stop.get("last_answer")), (ts(10, 11), ts(10, 10, 20)))

for name, kind, since in (("6-q-no-batch", "questions", ts(10, 10)), ("7-gate-no-event", "merge_gates", ts(10, 10)),
                          ("8-stop-no-event", "stops", ts(10, 10)), ("9-dead-driver", "stops", ts(10, 10))):
    it = items.get(name, {})
    in_section = any(i["flow"] == name for i in pair[kind])
    same("21 %s is a %s item with since %s, last_answer '' and quick_return 0" % (name, kind, since),
         (in_section, it.get("since"), it.get("last_answer"), it.get("score_parts", {}).get("quick_return")),
         (True, since, "", 0))
same("21 the dead-driver item is the driver-died stop", items.get("9-dead-driver", {}).get("cls"), "driver-died")
same("21 the no-batch question also has answered_at ''", items.get("6-q-no-batch", {}).get("answered_at"), "")

# ==== 27: each section is in order_key order; score, score_parts and hidden_repos are present ==============
p = make_flow("order", "1-qa", 1, "plan", "waiting_human", [ev(ts(10, 14, 59), "human_answer", via="reply")])
write_batch(p, ts(10, 14, 59, 30))                      # 30 + quick 30 = 60
p = make_flow("order", "2-qb", 2, "plan", "waiting_human", [])
write_batch(p, ts(9, 15))                               # 30 + age 5 = 35, one card
p = make_flow("order", "3-qc", 3, "plan", "waiting_human", [])
write_batch(p, ts(9, 15), ncards=2)                     # 35, two cards: after qb
p = make_flow("order", "4-qd", 4, "plan", "waiting_human", [])
write_batch(p, ts(10, 14))                              # 30
make_flow("order", "5-ga", 5, "merge", "merge_gate", [ev(ts(10, 14), "merge_gate")])        # 30 + 10 = 40
make_flow("order", "6-gb", 6, "merge", "merge_gate", [ev(ts(8, 15), "merge_gate")])         # 30 + 15 + 10 = 55
make_flow("order", "7-gc", 7, "merge", "merge_gate", [ev(ts(10, 14, 29, 30), "human_answer", via="merge"),
                                                       ev(ts(10, 14, 30), "merge_gate")])  # 30 + 30 + 10 = 70
write_stop(make_flow("order", "8-sa", 8, "implement", "stopped", [ev(ts(10, 14), "stop")]))  # 30
write_stop(make_flow("order", "9-sb", 9, "implement", "stopped", [ev(ts(9, 15), "stop")]))   # 35
write_stop(make_flow("order", "10-sc", 10, "merge", "stopped", [ev(ts(10, 14), "stop")]),
           stage="merge")                                                                    # 30 + broken 100
write_stop(make_flow("order", "11-sd", 11, "implement", "stopped", [ev(ts(9, 14), "stop")]))  # 35, waited longer

order = inbox.collect("order", now=NOW)
same("27 questions in order (score, then fewer open cards)", [i["flow"] for i in order["questions"]],
     ["1-qa", "2-qb", "3-qc", "4-qd"])
same("27 question scores", [i["score"] for i in order["questions"]], [60, 35, 35, 30])
same("27 merge gates in order", [i["flow"] for i in order["merge_gates"]], ["7-gc", "6-gb", "5-ga"])
same("27 merge gate scores", [i["score"] for i in order["merge_gates"]], [70, 55, 40])
same("27 stops in order (a broken merge first, then by score, then the longest wait)",
     [i["flow"] for i in order["stops"]], ["10-sc", "11-sd", "9-sb", "8-sa"])
same("27 stop scores", [i["score"] for i in order["stops"]], [130, 35, 35, 30])
same("27 a broken-merge stop's parts",
     order["stops"][0]["score_parts"] if order["stops"] else None,
     {"priority": 30, "age": 0, "quick_return": 0, "kind": 0, "broken_merge": 100})

_KIND = {"questions": "question", "merge_gates": "merge_gate", "stops": "stop"}


def keys_of(data, section):
    kind = _KIND[section]
    out = []
    for i in data[section]:
        since = score.parse_moment(i.get("since"))
        wait = (NOW - since).total_seconds() if since else 0.0
        cards = len(i.get("cards") or []) if kind == "question" else 0
        out.append(score.order_key(int(i["score"]), kind, cards, wait))
    return out


for data, label in ((order, "order"), (pair, "pair")):
    for section in ("questions", "merge_gates", "stops"):
        ks = keys_of(data, section)
        h.test_result("27 %s %s are sorted by score.order_key" % (label, section), ks == sorted(ks), repr(ks))
        h.test_result("27 every %s %s item has an int score equal to the sum of its score_parts" % (label, section),
                      all(isinstance(i.get("score"), int) and isinstance(i.get("score_parts"), dict)
                          and sorted(i["score_parts"]) == ["age", "broken_merge", "kind", "priority", "quick_return"]
                          and i["score"] == sum(i["score_parts"].values()) for i in data[section]),
                      repr(data[section]))
    same("27 %s result has hidden_repos []" % label, data.get("hidden_repos"), [])


# ==== 28: a repo hidden in Tower is left out of an unscoped `flow3 inbox` ===================================

def call(argv, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    old = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv, stages=STAGES)
    finally:
        sys.stdin = old
    return rc, out.getvalue(), err.getvalue()


write_batch(make_flow("a", "1-a-ask", 1, "plan", "waiting_human", []), ts(10, 14))
write_stop(make_flow("a", "2-a-stop", 2, "implement", "stopped", [ev(ts(10, 14), "stop")]))
write_batch(make_flow("b", "1-b-ask", 1, "plan", "waiting_human", []), ts(10, 14))
(TMP / "tower" / "view.json").write_text(json.dumps({"repos": {"a": {"shown": False}, "b": {"shown": True}}}))
HIDDEN_LINE = "Hidden in Tower, not listed: a. Use --repo NAME to see one."

rc, out, err = call(["inbox", "--json"])
data = json.loads(out) if rc == 0 else {}
all_items = [i for key in ("questions", "merge_gates", "stops") for i in data.get(key, [])]
h.test_result("28 inbox --json (no scope) has no flow and no item from repo a, and does list b",
              rc == 0 and not [r for r in data["flows"] if r["repo"] == "a"]
              and not [i for i in all_items if i["repo"] == "a"]
              and [i["flow"] for i in all_items if i["repo"] == "b"] == ["1-b-ask"], out + err)
same("28 inbox --json (no scope) names a in hidden_repos", data.get("hidden_repos"), ["a"])
rc, out, err = call(["inbox"])
h.test_result("28 inbox (no scope) lists no flow from a and lists b",
              rc == 0 and "a/1-a-ask" not in out and "a/2-a-stop" not in out and "b/1-b-ask" in out, out + err)
same("28 inbox (no scope) prints the hidden line exactly once",
     [ln for ln in out.splitlines() if "Hidden in Tower" in ln], [HIDDEN_LINE])
rc, out, err = call(["inbox", "--repo", "a"])
h.test_result("28 inbox --repo a lists a's flows and prints no hidden line",
              rc == 0 and "a/1-a-ask" in out and "a/2-a-stop" in out and "Hidden in Tower" not in out, out + err)
rc, out, err = call(["inbox", "--repo", "a", "--json"])
data = json.loads(out) if rc == 0 else {}
same("28 inbox --repo a --json lists a's items, and hidden_repos is []",
     (sorted(i["flow"] for key in ("questions", "merge_gates", "stops") for i in data.get(key, [])),
      data.get("hidden_repos")), (["1-a-ask", "2-a-stop"], []))
rc, out, err = call(["status"])
h.test_result("28 status (no scope) still lists a's flows", rc == 0 and "a/1-a-ask" in out and "a/2-a-stop" in out,
              out + err)


# ==== 26a / 26b: quick_return end to end through the real writers and the fake stages ======================
os.environ["FLOW3_HOME"] = str(HOME_B)
os.environ["TOWER_HOME"] = str(TMP / "tower-b")
NH = {"mode": "needs_human"}
plan_doc = {}


def plan(issue, stages):
    plan_doc[str(issue)] = stages
    PLAN.write_text(json.dumps(plan_doc))


origin = TMP / "proj-origin.git"
proj = TMP / "proj"
seeded_repo(TMP, origin, proj, {"README.md": "hi\n"}, set_head=True)
cfg = proj / ".claude" / "flow.yaml"
cfg.parent.mkdir(parents=True)
cfg.write_text('provider: "local"\ncheck:\n  full: "true"\n')
issues = origin / "flow3" / "issues"
issues.mkdir(parents=True)
for n in range(1, 9):
    (issues / ("%d.md" % n)).write_text("# Ticket %d\n\nBody of %d.\n" % (n, n))
REPO = repoconfig.repo_name(proj)
rc, out, err = call(["doctor", "--repo-root", str(proj)])
h.test_result("26 setup: doctor passes", rc == 0, out + err)


def flow_of(issue):
    return FlowDir.find(REPO, issue)


def answers_of(issue):
    return [e for e in flow_of(issue).events() if e.get("kind") == "human_answer"]


def quick_returns(issue):
    """(inbox quick_return, Tower quick_return, inbox last_answer) for the issue's question item."""
    moment = datetime.now(timezone.utc)
    got = inbox.collect(REPO, now=moment)
    mine = [i for i in got["questions"] if i["issue"] == issue]
    snap = reader.snapshot(REPO)
    entries = needs.queue({REPO: snap}, {}, {}, moment, top=0, with_entries=True)["entries"]
    tower = [e for e in entries if e["issue"] == issue]
    return (mine[0]["score_parts"]["quick_return"] if len(mine) == 1 else None,
            tower[0]["score_parts"]["quick_return"] if len(tower) == 1 else None,
            mine[0]["last_answer"] if len(mine) == 1 else None)


def run_to_park(issue):
    rc, out, err = call(["run", str(issue), "--repo-root", str(proj)])
    st = flow_of(issue).flow_state() if flow_of(issue) else None
    h.test_result("26 setup: #%d runs and parks on a question" % issue,
                  rc == 0 and st is not None and st.status == "waiting_human", out + err)


def batch_created(issue):
    return str((questions.open_batch(flow_of(issue)) or {}).get("created") or "")


# -- 26a: a reply that closes every card, then the next batch ---------------------------------------------
plan(1, {"plan": NH, "implement": NH})
run_to_park(1)
rc, out, err = call(["reply", "--repo", REPO, "--wait"], "#1: q-1-plan: go\n")
fl = flow_of(1)
h.test_result("26a the reply closes #1's cards and the flow parks on the next batch (implement)",
              rc == 0 and fl.flow_state().status == "waiting_human"
              and (questions.open_batch(fl) or {}).get("stage") == "implement", out + err)
ans = answers_of(1)
same("26a the reply wrote one human_answer (via reply)", [a.get("via") for a in ans], ["reply"])
qi, qt, last = quick_returns(1)
h.test_result("26a inbox.collect and Tower both give the next batch quick_return > 0",
              qi is not None and qt is not None and qi > 0 and qt > 0, "inbox %r, tower %r" % (qi, qt))
same("26a the next batch's last_answer is the reply's human_answer ts", last, ans[0]["ts"] if ans else None)

# -- 26a: merge --send-back, then the next card -----------------------------------------------------------
plan(2, {})
rc, out, err = call(["run", "2", "--repo-root", str(proj)])
h.test_result("26 setup: #2 reaches the merge gate", rc == 0 and flow_of(2).flow_state().status == "merge_gate",
              out + err)
plan(2, {s: NH for s in ("plan", "spec_tests", "implement", "review", "fix", "ship")})
rc, out, err = call(["merge", "2", "--repo", REPO, "--send-back", "tighten the docs", "--wait"])
h.test_result("26a send-back drives #2 to a new question batch",
              rc == 0 and flow_of(2).flow_state().status == "waiting_human" and bool(batch_created(2)), out + err)
ans = answers_of(2)
same("26a send-back wrote one human_answer (via send_back)", [a.get("via") for a in ans], ["send_back"])
qi, qt, last = quick_returns(2)
h.test_result("26a after send-back, inbox.collect and Tower both give quick_return > 0",
              qi is not None and qt is not None and qi > 0 and qt > 0, "inbox %r, tower %r" % (qi, qt))
same("26a the post-send-back batch's last_answer is the send_back ts", last, ans[0]["ts"] if ans else None)

# -- 26b: epic answer reuse closes the last card ----------------------------------------------------------
plan(3, {"plan": NH, "implement": NH})
run_to_park(3)
fl = flow_of(3)
ctx = cli._default_ctx(fl)
done = questions.apply_epic(
    ctx, {"q-3-plan": (Answer(question_id="q-3-plan", option_id="go", text="Go ahead", source="epic",
                              reason="the same question was answered in #1", ruling_id="R1"), None)},
    1, batch_created(3))
same("26b epic reuse answered the last card", done, {"answered": ["q-3-plan"], "complete": True})
rc, out, err = call(["drive", REPO, "3", "answered"])
h.test_result("26b after epic reuse the drive parks #3 on the next batch",
              rc == 0 and fl.flow_state().status == "waiting_human"
              and (questions.open_batch(fl) or {}).get("stage") == "implement", out + err)
same("26b epic reuse wrote no human_answer", answers_of(3), [])
same("26b after epic reuse, inbox and Tower quick_return are 0 and last_answer is ''", quick_returns(3), (0, 0, ""))

# -- 26b: resume --auto (and its human twin, which does count) --------------------------------------------
for issue, auto in ((4, True), (6, False)):
    plan(issue, {"plan": {"mode": "stop"}})
    rc, out, err = call(["run", str(issue), "--repo-root", str(proj)])
    h.test_result("26 setup: #%d stops at plan" % issue, rc == 2 and flow_of(issue).flow_state().status == "stopped",
                  out + err)
    plan(issue, {"plan": NH})
    argv = ["resume", REPO, str(issue)] + (["--auto"] if auto else [])
    rc, out, err = call(argv)
    h.test_result("26 %s parks #%d on a new batch" % (" ".join(argv[:1] + argv[3:]), issue),
                  rc == 0 and flow_of(issue).flow_state().status == "waiting_human", out + err)
same("26b resume --auto wrote no human_answer", answers_of(4), [])
same("26b after resume --auto, inbox and Tower quick_return are 0 and last_answer is ''", quick_returns(4),
     (0, 0, ""))
same("26 a plain resume wrote one human_answer (via resume)", [a.get("via") for a in answers_of(6)], ["resume"])
qi, qt, _ = quick_returns(6)
h.test_result("26 the plain-resume twin does get quick_return > 0 on both paths",
              qi is not None and qt is not None and qi > 0 and qt > 0, "inbox %r, tower %r" % (qi, qt))

# -- 26b: a partial reply (one of two cards), then the rest closed by epic reuse --------------------------
plan(5, {"plan": NH, "implement": NH})
run_to_park(5)
fl = flow_of(5)
qpath = fl.path / "questions.json"
doc = json.loads(qpath.read_text())
open_cards = [c for c in doc["cards"] if c.get("status") == "open"]
extra = dict(open_cards[0], id="q-5-extra", decision="Also decide the extra point?")
doc["cards"].append(extra)
qpath.write_text(json.dumps(doc))
rc, out, err = call(["reply", "--repo", REPO, "--wait"], "#5: q-5-plan: go\n")
h.test_result("26b the partial reply leaves #5 parked with q-5-extra open",
              rc == 0 and "still open" in out and fl.flow_state().status == "waiting_human"
              and [c["id"] for c in (questions.open_batch(fl) or {}).get("cards", []) if c.get("status") == "open"]
              == ["q-5-extra"], out + err)
same("26b a partial reply wrote no human_answer", answers_of(5), [])
same("26b after the partial reply, the still-open batch has quick_return 0 on both paths", quick_returns(5),
     (0, 0, ""))
done = questions.apply_epic(
    cli._default_ctx(fl),
    {"q-5-extra": (Answer(question_id="q-5-extra", option_id="go", text="Go ahead", source="epic",
                          reason="answered in #1", ruling_id="R2"), None)},
    1, batch_created(5))
rc, out, err = call(["drive", REPO, "5", "answered"])
h.test_result("26b partial reply + epic reuse closes the batch and #5 parks on the next one",
              done.get("complete") is True and rc == 0 and fl.flow_state().status == "waiting_human"
              and (questions.open_batch(fl) or {}).get("stage") == "implement", "%r %s" % (done, out + err))
same("26b after a partial reply finished by epic reuse, the next batch has quick_return 0 on both paths",
     quick_returns(5), (0, 0, ""))

h.summarize_and_exit()
