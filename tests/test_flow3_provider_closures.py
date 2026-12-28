#!/usr/bin/env python3
"""Issue closers and PR closing in scripts/flow3/provider.py: a local bare remote and a fake `gh`. No network."""

import _test_harness  # noqa: F401  (isolates direct runs)
import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-closers-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import provider  # noqa: E402
from scripts.flow3.provider import GithubProvider, IssueClosure, LocalProvider, ProviderError  # noqa: E402

h = Harness("Flow v3 provider: issue closers")


def case(name, fn):
    try:
        fn()
    except Exception as exc:
        h.test_result(name, False, repr(exc))
    else:
        h.test_result(name, True)


def raises(fn, cls=ProviderError):
    try:
        fn()
    except cls as exc:
        return exc
    raise AssertionError("did not raise %s" % cls.__name__)


def eq(got, want):
    assert got == want, "got %r, want %r" % (got, want)


# -- IssueClosure ----------------------------------------------------------------------------
def closure_values():
    sha = "0a" * 20
    for kwargs in ({"kind": "pr"}, {"kind": "pr", "pr": 2, "sha": sha}, {"kind": "commit", "sha": "z" * 40},
                   {"kind": "unknown", "pr": 2}, {"kind": "pr", "pr": 2, "via_pr": 3}):
        raises(lambda: IssueClosure(issue=1, **kwargs), ValueError)
    for c in (IssueClosure(1, "pr", pr=2), IssueClosure(1, "commit", sha=sha, via_pr=3),
              IssueClosure(1, "commit", sha=sha), IssueClosure(1, "unknown")):
        eq(c.to_json(), {"version": 1, "issue": 1, "kind": c.kind, "pr": c.pr, "sha": c.sha, "via_pr": c.via_pr})
        eq(IssueClosure.from_json(json.loads(json.dumps(c.to_json()))), c)
    good = IssueClosure(1, "unknown").to_json()
    for bad in (None, [good], dict(good, version=2), dict(good, issue=True)):
        raises(lambda: IssueClosure.from_json(bad), ValueError)


case("T1 IssueClosure validation and round trip", closure_values)


# -- Local closer files (no git needed) ------------------------------------------------------
def local(name):
    prov = LocalProvider(TMP / name, "repo")
    return prov, TMP / name / "flow3" / "issues"


def put(path, closure):
    path.write_text(json.dumps(closure.to_json()))


def lookup():
    prov, issues = local("lookup")
    a, b, c = (prov.create_issue(t, "body") for t in "abc")
    put(issues / ("%d.closer.json" % a), IssueClosure(a, "pr", pr=4))
    put(issues / ("%d.closer.json" % c), IssueClosure(c, "pr", pr=5))
    for n in (b, c):
        (issues / ("%d.closed" % n)).write_text("")
    eq(prov.issue_closures([a, b, c, 404]), {a: None, b: IssueClosure(b, "unknown"), c: IssueClosure(c, "pr", pr=5)})


def corrupt():
    prov, issues = local("corrupt")
    n = prov.create_issue("a", "body")
    (issues / ("%d.closed" % n)).write_text("")
    good = IssueClosure(n, "pr", pr=4).to_json()
    for text in ("", "{nope", "[1]", json.dumps(dict(good, pr="4")), json.dumps(dict(good, issue=n + 1))):
        (issues / ("%d.closer.json" % n)).write_text(text)
        raises(lambda: prov.issue_closures([n]))


def record():
    prov, issues = local("record")
    n = prov.create_issue("a", "body")
    first, other = IssueClosure(n, "pr", pr=4), IssueClosure(n, "pr", pr=5)
    path, marker = issues / ("%d.closer.json" % n), issues / ("%d.closed" % n)
    assert prov.record_closure(first) is True
    marker.write_text("")
    before = path.read_bytes()
    assert prov.record_closure(other) is False
    eq(path.read_bytes(), before)
    marker.unlink()
    assert prov.record_closure(first) is False
    raises(lambda: prov.record_closure(IssueClosure(404, "unknown")))


def replace_stale():
    prov, issues = local("stale")
    n = prov.create_issue("a", "body")
    path = issues / ("%d.closer.json" % n)
    put(path, IssueClosure(n, "pr", pr=4))
    before = path.read_bytes()
    assert prov.record_closure(IssueClosure(n, "pr", pr=5)) is True
    eq([p.read_bytes() for p in issues.glob("%d.closer.*.stale.json" % n)], [before])
    eq(IssueClosure.from_json(json.loads(path.read_text())), IssueClosure(n, "pr", pr=5))


case("T2 local issue_closures: open, unknown, recorded, missing", lookup)
case("T3 local issue_closures: a bad closer file raises", corrupt)
case("T4 local record_closure: first write wins", record)
case("T5 local record_closure: an old closer on a reopened issue is set aside", replace_stale)


# -- Local merges and closes (one git sandbox) -----------------------------------------------
def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


ORIGIN, CLONE = TMP / "origin.git", TMP / "clone"
sh(["git", "init", "--bare", "-q", "-b", "main", str(ORIGIN)], TMP)
sh(["git", "clone", "-q", str(ORIGIN), str(CLONE)], TMP)
sh(["git", "config", "user.name", "t"], CLONE)
sh(["git", "config", "user.email", "t@example.invalid"], CLONE)
sh(["git", "commit", "-q", "--allow-empty", "-m", "init"], CLONE)
sh(["git", "push", "-q", "origin", "HEAD:main"], CLONE)
prov = LocalProvider(ORIGIN, "repo")
ISSUES = ORIGIN / "flow3" / "issues"
_branches = []


def issue():
    return prov.create_issue("an issue", "body")


def make_pr(*closes):
    """A pushed one-commit branch off the current main, and its PR. Returns (number, head sha)."""
    branch = "flow/%d" % (len(_branches) + 1)
    _branches.append(branch)
    sh(["git", "fetch", "-q", "origin"], CLONE)
    sh(["git", "checkout", "-q", "-B", branch, "origin/main"], CLONE)
    (CLONE / ("f%d.txt" % len(_branches))).write_text(branch)
    sh(["git", "add", "-A"], CLONE)
    sh(["git", "commit", "-q", "-m", branch], CLONE)
    sh(["git", "push", "-q", "origin", branch], CLONE)
    body = "\n".join("Closes #%d" % n for n in closes)
    return prov.open_pr(branch, "main", branch, body).number, sh(["git", "rev-parse", "HEAD"], CLONE)


def merge(*closes):
    number, head = make_pr(*closes)
    prov.merge_pr(number, head, "merge %d" % number)
    return number


def land(head):
    sh(["git", "push", "-q", "origin", "%s:refs/heads/main" % head], CLONE)


def record_of(number):
    return json.loads((ORIGIN / "flow3" / "prs" / ("%d.json" % number)).read_text())


def closed_by(number, *issues):
    eq(prov.issue_states(issues), {n: "closed" for n in issues})
    eq(prov.issue_closures(issues), {n: IssueClosure(n, "pr", pr=number) for n in issues})


def merge_closes():
    a, b = issue(), issue()
    number = merge(a, b)
    closed_by(number, a, b)
    assert "closes_pending" not in record_of(number)


def landed_closes():
    a = issue()
    number, head = make_pr(a)
    land(head)
    eq(prov.pr_state(number), "merged")
    closed_by(number, a)


def recovery(outside):
    a = issue()
    number, head = make_pr(a)
    if outside:
        land(head)

    def refuse(*args, **kwargs):
        raise PermissionError("no hard links")

    real, os.link = os.link, refuse
    try:
        raises(lambda: prov.pr_state(number) if outside else prov.merge_pr(number, head, "t"))
    finally:
        os.link = real
    eq(record_of(number)["state"], "merged")
    assert not (ISSUES / ("%d.closed" % a)).exists()
    eq(prov.pr_state(number), "merged")
    closed_by(number, a)


def first_closer_kept():
    a = issue()
    x = merge(a)
    merge(a)
    closed_by(x, a)
    (ISSUES / ("%d.closed" % a)).unlink()
    closed_by(merge(a), a)


def close_prs():
    number, _ = make_pr()
    eq(prov.close_pr(number), "closed")
    eq(prov.pr_state(number), "closed")
    eq(prov.close_pr(number), "already_closed")
    merged = merge()
    eq(prov.close_pr(merged), "merged")
    eq(prov.pr_state(merged), "merged")
    landed, head = make_pr()
    land(head)
    eq(prov.close_pr(landed), "merged")
    raises(lambda: prov.close_pr(999))


def merge_waits_for_lock():
    number, head = make_pr()
    land(head)
    thread = threading.Thread(target=prov.pr_state, args=(number,), daemon=True)
    with open(str(ORIGIN / "flow3" / ".prs.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        thread.start()
        thread.join(1.0)
        assert thread.is_alive(), "pr_state did not wait for the lock"
        eq(record_of(number)["state"], "open")
    thread.join(20)
    assert not thread.is_alive()
    eq(record_of(number)["state"], "merged")


def close_issue_after_reopen():
    a, b = issue(), issue()
    number = merge(a, b)
    before = (ISSUES / ("%d.closer.json" % a)).read_bytes()
    (ISSUES / ("%d.closed" % a)).unlink()
    prov.close_issue(a)
    eq(prov.issue_closures([a]), {a: IssueClosure(a, "unknown")})
    eq([p.read_bytes() for p in ISSUES.glob("%d.closer.*.stale.json" % a)], [before])
    prov.close_issue(b)
    closed_by(number, b)


case("T6 merge_pr records itself as closer of every issue", merge_closes)
case("T7 a branch landed outside merge_pr is recorded as closer", landed_closes)
case("T8 merge_pr recovers from a failed closer write", lambda: recovery(False))
case("T8 pr_state recovers from a failed closer write", lambda: recovery(True))
case("T9 the first closer is kept until the issue is reopened", first_closer_kept)
case("T10 local close_pr outcomes", close_prs)
case("T15 recording a merge waits for the prs lock", merge_waits_for_lock)
case("T16 close_issue after a reopen drops the old closer", close_issue_after_reopen)


# -- GitHub (fake gh) ------------------------------------------------------------------------
# For graphql, `nodes` are keyed by issue number and answered under whatever alias the query gave that number.
FAKE_GH = '''#!/usr/bin/env python3
import json, os, re, sys
argv = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as fh:
    fh.write(json.dumps(argv) + "\\n")
resp = json.load(open(os.environ["FAKE_GH_FIXTURE"])).get(" ".join(argv[:2]), {"code": 99})
if "nodes" in resp:
    query = next(a for a in argv if a.startswith("query="))
    pairs = re.findall(r"(\\w+)\\s*:\\s*issue(?:OrPullRequest)?\\s*\\(\\s*number\\s*:\\s*(\\d+)", query)
    doc = {"data": {"repository": {alias: resp["nodes"].get(n) for alias, n in pairs}}}
    if resp.get("errors"):
        doc["errors"] = resp["errors"]
    resp = dict(resp, stdout=json.dumps(doc))
sys.stdout.write(resp.get("stdout", ""))
sys.stderr.write(resp.get("stderr", ""))
sys.exit(resp.get("code", 0))
'''
GH, LOG, FIXTURE = TMP / "gh", TMP / "gh.log", TMP / "fixture.json"
GH.write_text(FAKE_GH)
GH.chmod(GH.stat().st_mode | stat.S_IEXEC)
os.environ["FAKE_GH_LOG"] = str(LOG)
os.environ["FAKE_GH_FIXTURE"] = str(FIXTURE)
SLUG = "example-org/example-repo"
ghp = GithubProvider(SLUG, gh_bin=str(GH))


def fixture(responses):
    FIXTURE.write_text(json.dumps(responses))
    LOG.write_text("")


def calls():
    return [json.loads(x) for x in LOG.read_text().splitlines()]


def node(state, *closers):
    events = [{"__typename": "ClosedEvent", "closer": c} for c in closers]
    return {"__typename": "Issue", "state": state, "timelineItems": {"nodes": events}}


def pull(number):
    return {"__typename": "PullRequest", "number": number, "state": "MERGED", "merged": True,
            "repository": {"nameWithOwner": SLUG}, "baseRepository": {"nameWithOwner": SLUG}}


def gh_closures():
    sha = "ABCDEF0123" * 4
    commit = {"__typename": "Commit", "oid": sha, "associatedPullRequests": {"nodes": [pull(12)]}}
    nodes = {"1": node("CLOSED", pull(11)), "2": node("CLOSED", commit), "3": node("CLOSED", None),
             "4": node("CLOSED"), "5": node("OPEN", pull(13))}
    missing = {"type": "NOT_FOUND", "message": "Could not resolve to an Issue with the number of 6."}
    fixture({"api graphql": {"nodes": nodes, "errors": [missing], "code": 1, "stderr": "gh: not found"}})
    eq(ghp.issue_closures([1, 2, 3, 4, 5, 6]),
       {1: IssueClosure(1, "pr", pr=11), 2: IssueClosure(2, "commit", sha=sha.lower(), via_pr=12),
        3: IssueClosure(3, "unknown"), 4: IssueClosure(4, "unknown"), 5: None})
    eq(len(calls()), 1)
    argv = calls()[0]
    query = next(a for a in argv if a.startswith("query="))
    for var in ("owner=example-org", "name=example-repo"):
        eq(argv[argv.index(var) - 1], "-f")
    assert "example-org" not in query and "example-repo" not in query, query
    assert "ClosedEvent" in query and re.search(r"last\s*:\s*1\b", query), query
    fixture({})
    eq(ghp.issue_closures([]), {})
    eq(calls(), [])


def gh_closures_errors():
    forbidden = {"type": "FORBIDDEN", "message": "Resource not accessible"}
    for resp in ({"code": 1, "stderr": "gh: offline"}, {"stdout": "<html>"},
                 {"stdout": json.dumps({"data": {"repository": None}})},
                 {"nodes": {"1": node("CLOSED", pull(11))}, "errors": [forbidden], "code": 1}):
        fixture({"api graphql": resp})
        raises(lambda: ghp.issue_closures([1]))


def gh_record():
    fixture({})
    assert ghp.record_closure(IssueClosure(1, "unknown")) is False
    eq(calls(), [])


def gh_close_pr():
    def view(state):
        return {"stdout": json.dumps({"state": state})}

    failed = {"code": 1, "stderr": "close-refused-xyz"}
    for resp in ({}, {"stderr": "! Pull request %s#7 is already closed\n" % SLUG}):
        fixture({"pr close": resp})
        eq(ghp.close_pr(7), "closed")
        eq(calls()[0], ["pr", "close", "7", "-R", SLUG])
    for state, outcome in (("MERGED", "merged"), ("CLOSED", "already_closed")):
        fixture({"pr close": failed, "pr view": view(state)})
        eq(ghp.close_pr(7), outcome)
    for seen in (view("OPEN"), {"code": 1, "stderr": "view failed too"}):
        fixture({"pr close": failed, "pr view": seen})
        assert "close-refused-xyz" in str(raises(lambda: ghp.close_pr(7)))


case("T11 github issue_closures maps closers in one call", gh_closures)
case("T12 github issue_closures raises on a failed lookup", gh_closures_errors)
case("T13 github record_closure does nothing", gh_record)
case("T14 github close_pr outcomes", gh_close_pr)

h.summarize_and_exit()
