#!/usr/bin/env python3

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, files=None):
    """A bare origin plus a clone with main pushed. Returns (clone, origin)."""
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    for rel, text in (files or {"README.md": "hi\n"}).items():
        p = clone / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    return clone, origin


def commit_push(clone, rel, text, msg, branch="main"):
    p = clone / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", msg], clone)
    sh(["git", "push", "-q", "origin", "HEAD:" + branch], clone)
    return sh(["git", "rev-parse", "HEAD"], clone)

from scripts.flow3 import provider, repoconfig  # noqa: E402
from scripts.flow3.provider import BaseMoved, ProviderError  # noqa: E402

h = Harness("Flow v3 provider")


def _raises_nie():
    try:
        provider.Provider().list_followups(1)
    except NotImplementedError as exc:
        return exc
    return None
CFG = repoconfig.parse("provider: local\ncheck: {full: 'true'}\n")


def rev(origin, ref):
    return sh(["git", "rev-parse", ref], origin)


def count(origin, ref="main"):
    return int(sh(["git", "rev-list", "--count", ref], origin))


def feature(clone, branch, rel, text):
    sh(["git", "checkout", "-q", "-B", branch, "origin/main"], clone)
    (clone / rel).parent.mkdir(parents=True, exist_ok=True)
    (clone / rel).write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "work on " + branch], clone)
    sh(["git", "commit", "-q", "--allow-empty", "-m", "second commit"], clone)
    sh(["git", "push", "-q", "origin", branch], clone)
    return sh(["git", "rev-parse", "HEAD"], clone)


clone, origin = make_repo("p1", {"base.txt": "base\n"})
prov = provider.for_repo(clone, CFG)
h.test_result("for_repo local gives LocalProvider", isinstance(prov, provider.LocalProvider) and prov.name == "local")
try:
    provider.for_repo(clone, repoconfig.parse("provider: github\ncheck: {full: x}\n"))
    ok = False
except ProviderError as exc:
    ok = "owner/name" in str(exc)
h.test_result("for_repo github with a non-GitHub origin raises ProviderError", ok)

# issues
n1 = prov.create_issue("First thing", "Do the first thing.\nMore.")
n2 = prov.create_issue("Second thing", "Needs the first.", depends_on=[n1])
h.test_result("issue numbers allocate in order", (n1, n2) == (1, 2))
i2 = prov.get_issue(n2)
h.test_result("issue parsed: title, deps, state", i2.title == "Second thing" and i2.depends_on == (1,)
              and i2.state == "open" and "Needs the first." in i2.body, str(i2))
(origin / "flow3" / "issues" / "9.md").write_text("# Hand written\n\nSome text\nDepends on: #4, #5\n")
i9 = prov.get_issue(9)
h.test_result("hand-written issue with Depends on", i9.title == "Hand written" and i9.depends_on == (4, 5), str(i9))
h.test_result("an issue with no comments file has no comments", i9.comments == ())
(origin / "flow3" / "issues" / "9.comments.json").write_text(
    '[{"author": "ann", "created": "2026-03-01", "body": "Use the short form."},'
    ' {"author": "bob", "association": "none", "body": "Drive-by."}, {"author": "cy", "body": ""}]')
c9 = prov.get_issue(9).comments
h.test_result("local comments file: read in order, empty dropped, member unless it says otherwise",
              [(c.author, c.from_member, c.body) for c in c9]
              == [("ann", True, "Use the short form."), ("bob", False, "Drive-by.")], str(c9))
(origin / "flow3" / "issues" / "9.comments.json").write_text("{not json")
try:
    prov.get_issue(9)
    ok = False
except ProviderError:
    ok = True
h.test_result("a broken comments file raises ProviderError", ok)
(origin / "flow3" / "issues" / "9.comments.json").unlink()
(origin / "flow3" / "issues" / "9.closed").write_text("")
h.test_result("closed marker gives state closed", prov.get_issue(9).state == "closed")
h.test_result("issue_states: closed by marker, open without, unknown numbers omitted (#783)",
              prov.issue_states([9, 1, 404, 9]) == {9: "closed", 1: "open"} and prov.issue_states([]) == {},
              repr(prov.issue_states([9, 1, 404])))
try:
    prov.get_issue(404)
    ok = False
except ProviderError:
    ok = True
h.test_result("missing issue raises ProviderError", ok)

# add_sub_issue (#944): appends to <parent>.subissues.json, creating it, and never adds a child twice
h.test_result("no sub-issues file reads as none", prov.sub_issues(n1) == [])
prov.add_sub_issue(n1, n2)
prov.add_sub_issue(n1, 9)
prov.add_sub_issue(n1, n2)
h.test_result("add_sub_issue writes the file, in order, without duplicates", prov.sub_issues(n1) == [n2, 9],
              repr(prov.sub_issues(n1)))

# PRs
try:
    prov.open_pr("nope", "main", "t", "b")
    ok = False
except ProviderError:
    ok = True
h.test_result("open_pr requires the branch on the remote", ok)
head = feature(clone, "flow/1-first", "feat.txt", "feat\n")
pr = prov.open_pr("flow/1-first", "main", "First thing", "Closes #1")
h.test_result("open_pr record", pr.number == 1 and pr.url == "local://p1-origin/pr/1" and pr.state == "open"
              and pr.branch == "flow/1-first" and pr.base == "main", str(pr))
h.test_result("find_pr finds it", prov.find_pr("flow/1-first") == pr and prov.find_pr("other") is None)
h.test_result("pr_state open", prov.pr_state(1) == "open")
head2 = feature(clone, "flow/2-second", "two.txt", "two\n")
pr2 = prov.open_pr("flow/2-second", "main", "Second", "no close line")
h.test_result("PR numbers allocate in order", pr2.number == 2)

# stale head sha
before = rev(origin, "main")
try:
    prov.merge_pr(1, "0" * 40, "First thing")
    ok = False
except BaseMoved:
    ok = False
except ProviderError as exc:
    ok = "head moved" in str(exc)
h.test_result("stale head sha raises ProviderError (not BaseMoved)", ok)
h.test_result("stale head leaves base untouched", rev(origin, "main") == before)

# squash merge lands exactly one commit
prov.merge_pr(1, head, "First thing (#1)")
h.test_result("squash adds exactly one commit", count(origin) == 2, str(count(origin)))
h.test_result("squash subject is the title", sh(["git", "log", "-1", "--format=%s", "main"], origin) == "First thing (#1)")
h.test_result("squash carries the change", "feat.txt" in sh(["git", "ls-tree", "--name-only", "main"], origin))
h.test_result("PR marked merged", prov.pr_state(1) == "merged" and prov.find_pr("flow/1-first").state == "merged")
h.test_result("Closes #1 closes the issue", prov.get_issue(1).state == "closed" and prov.get_issue(2).state == "open")
h.test_result("remote branch deleted", sh(["git", "branch", "--list", "flow/1-first"], origin) == "")
try:
    prov.merge_pr(1, head, "again")
    ok = False
except ProviderError:
    ok = True
h.test_result("merging a merged PR raises ProviderError", ok)

# base moved with a conflict
sh(["git", "checkout", "-q", "main"], clone)
sh(["git", "pull", "-q", "origin", "main"], clone)
c_head = feature(clone, "flow/3-conflict", "shared.txt", "from branch\n")
pr3 = prov.open_pr("flow/3-conflict", "main", "Conflicting", "")
sh(["git", "checkout", "-q", "main"], clone)
sh(["git", "pull", "-q", "origin", "main"], clone)
base_after = commit_push(clone, "shared.txt", "from main\n", "main also edits shared")
try:
    prov.merge_pr(3, c_head, "Conflicting")
    ok = False
except BaseMoved:
    ok = True
h.test_result("conflict with moved base raises BaseMoved", ok)
h.test_result("BaseMoved leaves base untouched", rev(origin, "main") == base_after)
h.test_result("PR stays open after BaseMoved", prov.pr_state(3) == "open")

# non-conflicting moved base still merges (squash happens on current base)
h2 = feature(clone, "flow/4-ok", "four.txt", "four\n")
pr4 = prov.open_pr("flow/4-ok", "main", "Four", "Closes #2")
sh(["git", "checkout", "-q", "main"], clone)
sh(["git", "pull", "-q", "origin", "main"], clone)
commit_push(clone, "unrelated.txt", "u\n", "unrelated")
n_before = count(origin)
prov.merge_pr(4, h2, "Four")
h.test_result("moved base without conflict merges one commit", count(origin) == n_before + 1)
h.test_result("Closes #2 closed issue 2", prov.get_issue(2).state == "closed")

# CLI
def cli(*args):
    return subprocess.run([sys.executable, "-m", "scripts.flow3.provider"] + list(args), cwd=str(ROOT),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


h5 = feature(clone, "flow/5-cli", "five.txt", "five\n")
pr5 = prov.open_pr("flow/5-cli", "main", "Five", "Closes #3")
r = cli("new-issue", "--repo-root", str(clone), "--title", "CLI issue", "--body", "text", "--depends", "1,2")
num = int(r.stdout.strip()) if r.returncode == 0 else -1
h.test_result("CLI new-issue prints the number", r.returncode == 0 and num == prov.get_issue(num).number
              and prov.get_issue(num).depends_on == (1, 2), r.stderr)
r = cli("merge-local", "--repo-root", str(clone), "--pr", "5", "--head", "1" * 40, "--title", "Five")
h.test_result("CLI merge-local exit 1 on a moved head", r.returncode == 1, "%d %s" % (r.returncode, r.stderr))
r = cli("merge-local", "--repo-root", str(clone), "--pr", "5", "--head", h5, "--title", "Five")
h.test_result("CLI merge-local exit 0 on success", r.returncode == 0 and prov.pr_state(5) == "merged", r.stderr)
r = cli("merge-local", "--repo-root", str(clone), "--pr", "3", "--head", c_head, "--title", "Conflicting")
h.test_result("CLI merge-local exit 3 on BaseMoved", r.returncode == 3, "%d %s" % (r.returncode, r.stderr))

# a merge done outside the provider (the repo's own merge command pushes the branch to base)
sh(["git", "fetch", "--quiet", "origin"], clone)
sh(["git", "checkout", "--quiet", "-B", "main", "origin/main"], clone)
h9 = feature(clone, "flow/9-pushed", "nine.txt", "nine\n")
pr9 = prov.open_pr("flow/9-pushed", "main", "Nine", "Closes #2")
h.test_result("a PR whose commits are not on base stays open", prov.pr_state(pr9.number) == "open")
sh(["git", "push", "--quiet", "origin", "%s:refs/heads/main" % h9], clone)
h.test_result("a PR whose head landed on base reads as merged", prov.pr_state(pr9.number) == "merged"
              and prov.get_issue(2).state == "closed")

# ---- Provider tests for comments handling (D7, D8, D9, D10, D11, D12, D14, D16, D19, D20)

# D8: Local provider handles association default and explicit empty string (D8)
(origin / "flow3" / "issues" / "15.md").write_text("# Issue 15\n\nTest issue")
(origin / "flow3" / "issues" / "15.comments.json").write_text(json.dumps([
    {"author": "owner-default", "created": "2026-03-01", "body": "No association key"},
    {"author": "explicit-empty", "association": "", "created": "2026-03-02", "body": "Explicit empty"},
    {"author": "owner-explicit", "association": "owner", "created": "2026-03-03", "body": "Explicit owner"},
]))
c15 = prov.get_issue(15).comments
assocs = [(c.author, c.from_member) for c in c15]
h.test_result("missing association key defaults to owner (D8)",
              assocs[0] == ("owner-default", True), f"got {assocs[0]}")
h.test_result("explicit empty association is not a member (D8)",
              assocs[1] == ("explicit-empty", False), f"got {assocs[1]}")

# D10: Local provider sorts comments by created date, oldest first (D10)
(origin / "flow3" / "issues" / "16.md").write_text("# Issue 16\n\nTest issue")
(origin / "flow3" / "issues" / "16.comments.json").write_text(json.dumps([
    {"author": "u3", "created": "2026-03-03", "body": "Third"},
    {"author": "u1", "created": "2026-03-01", "body": "First"},
    {"author": "u2", "created": "2026-03-02", "body": "Second"},
]))
c16 = prov.get_issue(16).comments
bodies = [c.body for c in c16]
h.test_result("local provider sorts comments by created oldest-first (D10)",
              bodies == ["First", "Second", "Third"], f"got {bodies}")

# D10: Undated rows keep file order (D10 stable sort)
(origin / "flow3" / "issues" / "17.md").write_text("# Issue 17\n\nTest issue")
(origin / "flow3" / "issues" / "17.comments.json").write_text(json.dumps([
    {"author": "u1", "body": "No date 1"},
    {"author": "u2", "created": "2026-03-02", "body": "Dated"},
    {"author": "u3", "body": "No date 2"},
]))
c17 = prov.get_issue(17).comments
bodies17 = [c.body for c in c17]
h.test_result("undated rows keep file order in stable sort (D10)",
              bodies17[0] == "No date 1" and bodies17[-1] == "No date 2",
              f"got {bodies17}")

# D12: GitHub provider raises ProviderError when comments is not a list (D12)
(origin / "flow3" / "issues" / "18.md").write_text("# Issue 18\n\nTest issue")
try:
    # This test cannot run against LocalProvider; it's for GithubProvider
    # We'll test the error handling when a malformed comments.json is read
    (origin / "flow3" / "issues" / "18.comments.json").write_text('{"not": "a list"}')
    prov.get_issue(18)
    ok = False
except ProviderError as e:
    ok = "not a list" in str(e) or "must be" in str(e)
h.test_result("malformed comments field (non-list dict) raises ProviderError (D12)",
              ok, "error message should mention list")

# D12: Empty or null comments key is treated as no comments (D12)
(origin / "flow3" / "issues" / "19.md").write_text("# Issue 19\n\nTest issue")
(origin / "flow3" / "issues" / "19.comments.json").write_text('null')
try:
    c19 = prov.get_issue(19).comments
    ok = c19 == ()
except ProviderError:
    ok = False
h.test_result("null comments in JSON is treated as no comments (D12)",
              ok, f"got {c19 if ok else 'error'}")

# D20: Exception chaining - ProviderError includes the underlying error (D20)
(origin / "flow3" / "issues" / "20.md").write_text("# Issue 20\n\nTest issue")
(origin / "flow3" / "issues" / "20.comments.json").write_text("{corrupted json")
err_msg = ""
try:
    prov.get_issue(20)
    ok = False
except ProviderError as e:
    # Check that the exception message includes useful context
    err_msg = str(e)
    ok = "issue" in err_msg.lower() or "comments" in err_msg.lower()
h.test_result("ProviderError for corrupted JSON includes context (D20)",
              ok, ("error: " + err_msg) if err_msg else "ok")

# D7, D8: Type field handling - [1, {"body": "ok"}] should yield valid comments only (D17)
(origin / "flow3" / "issues" / "21.md").write_text("# Issue 21\n\nTest issue")
(origin / "flow3" / "issues" / "21.comments.json").write_text(json.dumps([
    1,  # Non-dict, should be dropped
    {"author": "valid", "body": "This is valid"}
]))
c21 = prov.get_issue(21).comments
h.test_result("non-dict items in comments array are skipped (D17)",
              len(c21) == 1 and c21[0].body == "This is valid",
              f"got {len(c21)} comments")

# D16: Optional comments file format - no comments returns empty tuple (D16)
(origin / "flow3" / "issues" / "22.md").write_text("# Issue 22\n\nNo comments file")
c22 = prov.get_issue(22).comments
h.test_result("missing comments.json file returns empty tuple (D16)",
              c22 == (), f"got {c22}")

# list_followups: open issue files whose body carries a follow-up marker, newest first
from scripts.flow3.followup_match import Marker, render_marker  # noqa: E402
MARK = render_marker(Marker(key="abc123abc123", flow="f", pr=None, severity="medium", files=("a.py",)))
issues_dir = origin / "flow3" / "issues"
(issues_dir / "31.md").write_text("# Marked one\n\nBody\n\n" + MARK + "\n")
(issues_dir / "32.md").write_text("# Marked but closed\n\n" + MARK + "\n")
(issues_dir / "32.closed").write_text("")
(issues_dir / "33.md").write_text("# Marked two\n\n" + MARK + "\n")
fu = prov.list_followups(10)
h.test_result("local list_followups lists open marked issues only, newest first",
              [(c.number, c.title) for c in fu] == [(33, "Marked two"), (31, "Marked one")], repr(fu))
h.test_result("local list_followups keeps the body with its marker", MARK in fu[-1].body, repr(fu[-1].body))
h.test_result("local list_followups honours the limit", [c.number for c in prov.list_followups(1)] == [33])
h.test_result("local list_followups with limit 0 is empty", prov.list_followups(0) == [])
h.test_result("the base provider raises NotImplementedError",
              isinstance(_raises_nie(), NotImplementedError))

# find_tracker and edit_issue_body (#981): the low-severity tracker issue
from scripts.flow3 import low_tracker  # noqa: E402
h.test_result("local find_tracker: no tracker issue gives None", prov.find_tracker() is None)
(issues_dir / "40.md").write_text("# Old tracker, closed\n\n" + low_tracker.new_body())
(issues_dir / "40.closed").write_text("")
(issues_dir / "42.md").write_text("# Second tracker\n\n" + low_tracker.new_body())
(issues_dir / "41.md").write_text("# " + low_tracker.TRACKER_TITLE + "\n\n" + low_tracker.new_body())
(issues_dir / "43.md").write_text("# Names the tag only\n\nflow3-low-tracker\n")
tr = prov.find_tracker()
h.test_result("local find_tracker: the lowest-numbered open issue whose body carries the tag",
              tr is not None and tr.number == 41 and tr.title == low_tracker.TRACKER_TITLE
              and low_tracker.is_tracker(tr.body), repr(tr))
prov.edit_issue_body(41, "New body\n- [ ] x\n")
got41 = prov.get_issue(41)
h.test_result("local edit_issue_body replaces the body and keeps the title line",
              got41.title == low_tracker.TRACKER_TITLE and got41.body == "New body\n- [ ] x"
              and (issues_dir / "41.md").read_text().startswith("# " + low_tracker.TRACKER_TITLE + "\n\n"),
              repr(got41))
err_edit = None
try:
    prov.edit_issue_body(999, "x")
except provider.ProviderError as exc:
    err_edit = exc
h.test_result("local edit_issue_body of a missing issue is ProviderError", err_edit is not None)
for meth, args in (("find_tracker", ()), ("edit_issue_body", (1, "b"))):
    try:
        getattr(provider.Provider(), meth)(*args)
        nie = False
    except NotImplementedError:
        nie = True
    h.test_result("the base provider's %s raises NotImplementedError" % meth, nie)

# -- closers and merges: review fixes (#1183) --------------------------------------------------
import threading  # noqa: E402
import time  # noqa: E402


def fresh_local(name):
    clone, origin = make_repo(name)
    return clone, origin, provider.LocalProvider(origin, name)


def closed_pr_file(origin, number):
    return origin / "flow3" / "prs" / ("%d.json" % number)


# a non-UTF-8 closer file is a ProviderError, not a raw UnicodeDecodeError
clone_u, origin_u, prov_u = fresh_local("u8")
ia = prov_u.create_issue("Closed one", "body")
(origin_u / "flow3" / "issues" / ("%d.closed" % ia)).write_text("")
(origin_u / "flow3" / "issues" / ("%d.closer.json" % ia)).write_bytes(b"\xff")
try:
    prov_u.issue_closures([ia])
    got = None
except ProviderError as exc:
    got = exc
h.test_result("a non-UTF-8 closer on a closed issue raises ProviderError", got is not None, repr(got))
ib = prov_u.create_issue("Open one", "body")
(origin_u / "flow3" / "issues" / ("%d.closer.json" % ib)).write_bytes(b"\xff")
wrote = prov_u.record_closure(provider.IssueClosure(issue=ib, kind="pr", pr=1))
moved = list((origin_u / "flow3" / "issues").glob("%d.closer.*.stale.json" % ib))
h.test_result("a non-UTF-8 closer on an open issue is moved aside by record_closure",
              wrote is True and len(moved) == 1, repr((wrote, moved)))

# closed by close_issue, then a merge says Closes #n: the merge is not the closer
clone_c, origin_c, prov_c = fresh_local("late")
ic = prov_c.create_issue("Already closed", "b")
prov_c.close_issue(ic)
head_c = feature(clone_c, "flow/9-late", "late.txt", "late\n")
pr_c = prov_c.open_pr("flow/9-late", "main", "Late", "Closes #%d" % ic)
prov_c.merge_pr(pr_c.number, head_c, "Late")
h.test_result("a merge does not claim an issue closed before it (kind unknown)",
              prov_c.issue_closures([ic])[ic] == provider.IssueClosure(issue=ic, kind="unknown"),
              repr(prov_c.issue_closures([ic])))

# close_pr waits for a merge_pr that is between its state check and its push
clone_r, origin_r, prov_r = fresh_local("race")
ir = prov_r.create_issue("Race issue", "b")
head_r = feature(clone_r, "flow/1-race", "race.txt", "race\n")
pr_r = prov_r.open_pr("flow/1-race", "main", "Race", "Closes #%d" % ir)
real_git = provider.gitops.git
racing: dict = {}


def pausing_git(args, *a, **k):
    if list(args[:1]) == ["push"] and "--delete" not in args and "thread" not in racing:
        racing["outcome"] = None

        def run_close():
            racing["outcome"] = prov_r.close_pr(pr_r.number)

        racing["thread"] = threading.Thread(target=run_close)
        racing["thread"].start()
        time.sleep(0.5)  # close_pr is now blocked on the merge lock
    return real_git(args, *a, **k)


provider.gitops.git = pausing_git
try:
    prov_r.merge_pr(pr_r.number, head_r, "Race")
finally:
    provider.gitops.git = real_git
racing["thread"].join(20)
h.test_result("close_pr started during a merge waits and returns merged",
              racing.get("outcome") == "merged" and prov_r.pr_state(pr_r.number) == "merged",
              repr(racing.get("outcome")))

# a reopened issue is not closed again by the retry of pending closes
clone_e, origin_e, prov_e = fresh_local("reopen")
ia2 = prov_e.create_issue("A", "b")
ib2 = prov_e.create_issue("B", "b")
head_e = feature(clone_e, "flow/1-two", "two.txt", "x\n")
pr_e = prov_e.open_pr("flow/1-two", "main", "Two", "Closes #%d\nCloses #%d" % (ia2, ib2))
real_write = prov_e._write_closer


def failing_write(closure):
    if closure.issue == ib2:
        raise ProviderError("disk full (test)")
    return real_write(closure)


prov_e._write_closer = failing_write
try:
    prov_e.merge_pr(pr_e.number, head_e, "Two")
except ProviderError:
    pass
del prov_e._write_closer
issues_e = origin_e / "flow3" / "issues"
a_closed_first = (issues_e / ("%d.closed" % ia2)).exists()
os.remove(str(issues_e / ("%d.closed" % ia2)))
state_e = prov_e.pr_state(pr_e.number)
h.test_result("a partly failed merge: a closed before b failed, and the retry closes b but not reopened a",
              a_closed_first and state_e == "merged" and not (issues_e / ("%d.closed" % ia2)).exists()
              and (issues_e / ("%d.closed" % ib2)).exists(), repr((a_closed_first, state_e)))

# the merge stops after the push, before the record is first written: pr_state still sees it as merged
clone_m, origin_m, prov_m = fresh_local("mc")
im = prov_m.create_issue("M", "b")
head_m = feature(clone_m, "flow/1-mc", "mc.txt", "mc\n")
pr_m = prov_m.open_pr("flow/1-mc", "main", "MC", "Closes #%d" % im)
real_mark = prov_m._mark_merged
marks = {"n": 0}


def mark_once(rec):
    marks["n"] += 1
    if marks["n"] == 1:
        raise ProviderError("interrupted before the first write (test)")
    return real_mark(rec)


prov_m._mark_merged = mark_once
try:
    prov_m.merge_pr(pr_m.number, head_m, "MC")
except ProviderError:
    pass
del prov_m._mark_merged
state_m = prov_m.pr_state(pr_m.number)
cl_m = prov_m.issue_closures([im])[im]
h.test_result("a merge interrupted after the push is found by pr_state, and the issue names it",
              state_m == "merged" and prov_m.close_pr(pr_m.number) == "merged"
              and cl_m == provider.IssueClosure(issue=im, kind="pr", pr=pr_m.number), repr((state_m, cl_m)))

# a persistent link failure: first merge raises (saying it is merged), retries still return merged
clone_k, origin_k, prov_k = fresh_local("link")
ik = prov_k.create_issue("K", "b")
head_k = feature(clone_k, "flow/1-link", "link.txt", "link\n")
pr_k = prov_k.open_pr("flow/1-link", "main", "Link", "Closes #%d" % ik)
real_link = os.link


def no_link(*a, **k):
    raise OSError("hard links not supported (test)")


os.link = no_link
first_msg = None
try:
    try:
        prov_k.merge_pr(pr_k.number, head_k, "Link")
    except ProviderError as exc:
        first_msg = str(exc)
    retry_state = prov_k.pr_state(pr_k.number)
    close_state = prov_k.close_pr(pr_k.number)
finally:
    os.link = real_link
pending = json.loads(closed_pr_file(origin_k, pr_k.number).read_text()).get("closes_pending") is True
h.test_result("a persistent link failure: merge says the PR is merged, retries return merged, closes stay pending",
              first_msg is not None and "is merged" in first_msg and retry_state == "merged"
              and close_state == "merged" and pending, repr((first_msg, retry_state, close_state)))

# close_pr re-checks under the prs lock: a record already merged is not overwritten
clone_s, origin_s, prov_s = fresh_local("stub")
hs = feature(clone_s, "flow/1-stub", "stub.txt", "stub\n")
pr_s = prov_s.open_pr("flow/1-stub", "main", "Stub", "")
rec_s = json.loads(closed_pr_file(origin_s, pr_s.number).read_text())
rec_s["state"] = "merged"
closed_pr_file(origin_s, pr_s.number).write_text(json.dumps(rec_s))
prov_s.pr_state = lambda n: "open"  # type: ignore[method-assign]
try:
    out_s = prov_s.close_pr(pr_s.number)
finally:
    del prov_s.pr_state
h.test_result("close_pr keeps a record already merged under the prs lock",
              out_s == "merged" and json.loads(closed_pr_file(origin_s, pr_s.number).read_text())["state"] == "merged",
              repr(out_s))

# GitHub closers from another repository (fake gh answers the graphql call from a file)
fake_gh = TMP / "fake-gh.sh"
fake_gh.write_text('#!/bin/sh\ncat "$FAKE_GH_JSON"\n')
fake_gh.chmod(0o755)
gh_count = {"n": 0}


def gh_closure(node):
    gh_count["n"] += 1
    path = TMP / ("gh-answer-%d.json" % gh_count["n"])
    path.write_text(json.dumps({"data": {"repository": {"i1": node}}}))
    os.environ["FAKE_GH_JSON"] = str(path)
    return provider.GithubProvider("owner/repo", gh_bin=str(fake_gh)).issue_closures([1]).get(1, "missing")


def closed_node(closer):
    return {"state": "CLOSED", "timelineItems": {"nodes": [{"closer": closer}]}}


other = {"nameWithOwner": "other/repo"}
h.test_result("a PR closer in another repository is kind unknown",
              gh_closure(closed_node({"__typename": "PullRequest", "number": 5, "repository": other}))
              == provider.IssueClosure(issue=1, kind="unknown"))
h.test_result("a PR closer in this repository (case-insensitive) is kind pr",
              gh_closure(closed_node({"__typename": "PullRequest", "number": 5,
                                      "repository": {"nameWithOwner": "Owner/Repo"}}))
              == provider.IssueClosure(issue=1, kind="pr", pr=5))
h.test_result("a commit closer in another repository is kind unknown",
              gh_closure(closed_node({"__typename": "Commit", "oid": "abcdef12", "repository": other,
                                      "associatedPullRequests": {"nodes": []}}))
              == provider.IssueClosure(issue=1, kind="unknown"))
h.test_result("an associated PR in another repository gives via_pr None",
              gh_closure(closed_node({"__typename": "Commit", "oid": "ABCDEF12",
                                      "associatedPullRequests": {"nodes": [{"number": 7, "repository": other}]}}))
              == provider.IssueClosure(issue=1, kind="commit", sha="abcdef12", via_pr=None))
null_state = None
try:
    gh_closure({"state": None})
except ProviderError as exc:
    null_state = exc
h.test_result("a null issue state is a ProviderError, not a closure", null_state is not None, repr(null_state))


def gh_renamed(repo_name_with_owner, closer):
    """A fake graphql answer whose repository reports `repo_name_with_owner` (the name after a rename)."""
    gh_count["n"] += 1
    path = TMP / ("gh-answer-%d.json" % gh_count["n"])
    path.write_text(json.dumps({"data": {"repository": {"nameWithOwner": repo_name_with_owner,
                                                        "i1": closed_node(closer)}}}))
    os.environ["FAKE_GH_JSON"] = str(path)
    return provider.GithubProvider("owner/repo", gh_bin=str(fake_gh)).issue_closures([1]).get(1, "missing")


renamed_pr = gh_renamed("new/repo", {"__typename": "PullRequest", "number": 5,
                                     "repository": {"nameWithOwner": "New/Repo"}})
h.test_result("after a rename, a PR closer under the new name is kind pr",
              renamed_pr == provider.IssueClosure(issue=1, kind="pr", pr=5), repr(renamed_pr))
renamed_other = gh_renamed("new/repo", {"__typename": "PullRequest", "number": 5,
                                        "repository": {"nameWithOwner": "third/repo"}})
h.test_result("after a rename, a closer from a third repository is still kind unknown",
              renamed_other == provider.IssueClosure(issue=1, kind="unknown"), repr(renamed_other))

# a retry skips an issue that was closed before the merge, so a reopened issue is not closed again
clone_x, origin_x, prov_x = fresh_local("skip")
ix_a = prov_x.create_issue("SA", "b")
ix_b = prov_x.create_issue("SB", "b")
prov_x.close_issue(ix_a)
head_x = feature(clone_x, "flow/1-skip", "skip.txt", "skip\n")
pr_x = prov_x.open_pr("flow/1-skip", "main", "Skip", "Closes #%d\nCloses #%d" % (ix_a, ix_b))
real_write_x = prov_x._write_closer


def fail_b(closure):
    if closure.issue == ix_b:
        raise ProviderError("disk full (test)")
    return real_write_x(closure)


prov_x._write_closer = fail_b
try:
    prov_x.merge_pr(pr_x.number, head_x, "Skip")
except ProviderError:
    pass
del prov_x._write_closer
issues_x = origin_x / "flow3" / "issues"
os.remove(str(issues_x / ("%d.closed" % ix_a)))
state_x = prov_x.pr_state(pr_x.number)
a_stays_open = not (issues_x / ("%d.closed" % ix_a)).exists()
no_pr_closer_a = not (issues_x / ("%d.closer.json" % ix_a)).exists()
b_closed_by_pr = prov_x.issue_closures([ix_b])[ix_b] == provider.IssueClosure(issue=ix_b, kind="pr",
                                                                              pr=pr_x.number)
h.test_result("a reopened issue skipped before a failed merge stays open on retry; the other issue is closed",
              state_x == "merged" and a_stays_open and no_pr_closer_a and b_closed_by_pr,
              repr((state_x, a_stays_open, no_pr_closer_a, b_closed_by_pr)))

# the record write that marks the PR merged fails: the error says the commits are on base, and a retry records it
clone_w, origin_w, prov_w = fresh_local("mfail")
head_w = feature(clone_w, "flow/1-mfail", "mf.txt", "mf\n")
pr_w = prov_w.open_pr("flow/1-mfail", "main", "MF", "")
real_save_w = prov_w._save_pr


def save_fail_merged(rec):
    if rec.get("state") == "merged":
        raise ProviderError("disk full (test)")
    return real_save_w(rec)


prov_w._save_pr = save_fail_merged
msg_w = None
try:
    prov_w.merge_pr(pr_w.number, head_w, "MF")
except ProviderError as exc:
    msg_w = str(exc)
del prov_w._save_pr
state_w = prov_w.pr_state(pr_w.number)
h.test_result("a merge whose merged record cannot be written says do not merge again, and a retry records it",
              msg_w is not None and "do not merge again" in msg_w.lower() and state_w == "merged",
              repr((msg_w, state_w)))

h.summarize_and_exit()
