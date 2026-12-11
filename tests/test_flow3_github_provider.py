#!/usr/bin/env python3
"""Tests for GithubProvider in scripts/flow3/provider.py, against a fake `gh` executable. No network."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-ghtest-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import provider  # noqa: E402
from scripts.flow3.provider import BaseMoved, GithubProvider, ProviderError  # noqa: E402

h = Harness("Flow v3 github provider")
SLUG = "example-org/example-repo"
LOG = TMP / "gh.log"
FIXTURE = TMP / "fixture.json"

FAKE_GH = '''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
entry = {"argv": argv}
if "--body-file" in argv:
    src = argv[argv.index("--body-file") + 1]
    entry["body_file_text"] = sys.stdin.read() if src == "-" else open(src).read()
with open(os.environ["FAKE_GH_LOG"], "a") as fh:
    fh.write(json.dumps(entry) + "\\n")
fixture = json.load(open(os.environ["FAKE_GH_FIXTURE"]))
resp = fixture.get(" ".join(argv[:2]), {"code": 0, "stdout": ""})
sys.stdout.write(resp.get("stdout", ""))
sys.stderr.write(resp.get("stderr", ""))
sys.exit(resp.get("code", 0))
'''
gh = TMP / "gh"
gh.write_text(FAKE_GH)
gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
os.environ["FAKE_GH_LOG"] = str(LOG)
os.environ["FAKE_GH_FIXTURE"] = str(FIXTURE)
os.environ["FLOW3_GH_BIN"] = str(gh)


def fixture(**responses: Dict[str, Any]) -> None:
    FIXTURE.write_text(json.dumps({k.replace("_", " "): v for k, v in responses.items()}))
    LOG.write_text("")


def calls() -> List[Dict[str, Any]]:
    return [json.loads(x) for x in LOG.read_text().splitlines() if x.strip()]


def last_argv() -> List[str]:
    return calls()[-1]["argv"]


def ok(obj: Any) -> Dict[str, Any]:
    return {"code": 0, "stdout": json.dumps(obj)}


def raises(fn: Any, cls: type) -> Optional[ProviderError]:
    try:
        fn()
    except cls as exc:
        return exc  # type: ignore[no-any-return]
    return None


prov = GithubProvider(SLUG)
h.test_result("FLOW3_GH_BIN picks the binary", prov.gh_bin == str(gh))
h.test_result("name is github", prov.name == "github")

# -- origin url parsing
for url in ("https://github.com/example-org/example-repo.git", "https://github.com/example-org/example-repo",
            "git@github.com:example-org/example-repo.git", "ssh://git@github.com/example-org/example-repo.git",
            "https://github.com/example-org/example-repo/"):
    h.test_result("parse_remote_url %s" % url, provider.parse_remote_url(url) == SLUG, provider.parse_remote_url(url))
h.test_result("parse_remote_url rejects a path",
              raises(lambda: provider.parse_remote_url("/tmp/some/dir"), ProviderError) is not None)

# -- get_issue
fixture(issue_view=ok({"number": 7, "title": "Add a thing", "state": "OPEN",
                       "body": "Intro\nDepends on #12, #13\nblocked by: #14\nbody #99 not a dep\n"}))
issue = prov.get_issue(7)
argv = last_argv()
h.test_result("get_issue argv", argv[:3] == ["issue", "view", "7"] and "-R" in argv
              and argv[argv.index("-R") + 1] == SLUG and "--json" in argv and "--jq" not in argv, str(argv))
h.test_result("get_issue parses fields", issue.number == 7 and issue.title == "Add a thing"
              and issue.state == "open", str(issue))
h.test_result("depends_on parsed from Depends on / Blocked by lines", issue.depends_on == (12, 13, 14),
              str(issue.depends_on))
h.test_result("get_issue asks gh for the comments too",
              "comments" in argv[argv.index("--json") + 1].split(","), str(argv))
h.test_result("an issue with no comments field has no comments", issue.comments == ())
fixture(issue_view=ok({"number": 7, "title": "Add a thing", "state": "OPEN", "body": "The ticket.", "comments": [
    {"author": {"login": "later"}, "authorAssociation": "NONE", "createdAt": "2026-03-02T10:00:00Z", "body": "second"},
    {"author": {"login": "owner1"}, "authorAssociation": "OWNER", "createdAt": "2026-03-01T10:00:00Z", "body": "first"},
    {"author": {"login": "spam"}, "authorAssociation": "NONE", "createdAt": "2026-03-03T10:00:00Z", "body": "hidden",
     "isMinimized": True},
    {"author": None, "authorAssociation": "MEMBER", "createdAt": "2026-03-04T10:00:00Z", "body": "  "},
    {"author": None, "authorAssociation": "COLLABORATOR", "createdAt": "2026-03-05T10:00:00Z", "body": "third"}]}))
ic = prov.get_issue(7)
h.test_result("comments are kept apart from the body", ic.body == "The ticket." and len(ic.comments) == 3, str(ic))
h.test_result("comments are oldest first, hidden and empty ones dropped",
              [c.body for c in ic.comments] == ["first", "second", "third"], str(ic.comments))
h.test_result("a comment carries its author and whether they are a project member",
              [(c.author, c.from_member) for c in ic.comments]
              == [("owner1", True), ("later", False), ("unknown", True)], str(ic.comments))
fixture(issue_view=ok({"number": 8, "title": "t", "state": "CLOSED", "body": None}))
i8 = prov.get_issue(8)
h.test_result("closed issue with null body", i8.state == "closed" and i8.body == "" and i8.depends_on == ())
fixture(issue_view={"code": 1, "stderr": "no issue found"})
err = raises(lambda: prov.get_issue(9), ProviderError)
h.test_result("get_issue failure is ProviderError with stderr", err is not None and "no issue found" in str(err))

# -- find_pr
rows = [{"number": 3, "url": "https://example.invalid/pull/3", "headRefName": "feat", "baseRefName": "main",
         "state": "CLOSED"},
        {"number": 4, "url": "https://example.invalid/pull/4", "headRefName": "feat", "baseRefName": "main",
         "state": "OPEN"},
        {"number": 5, "url": "https://example.invalid/pull/5", "headRefName": "feat-other", "baseRefName": "main",
         "state": "OPEN"}]
fixture(pr_list=ok(rows))
pr = prov.find_pr("feat")
argv = last_argv()
h.test_result("find_pr argv", argv[:2] == ["pr", "list"] and argv[argv.index("--head") + 1] == "feat"
              and argv[argv.index("-R") + 1] == SLUG and "--jq" not in argv, str(argv))
h.test_result("find_pr picks the open PR for the exact branch", pr is not None and pr.number == 4
              and pr.state == "open" and pr.branch == "feat" and pr.base == "main", str(pr))
fixture(pr_list=ok([rows[0]]))
h.test_result("find_pr ignores closed PRs", prov.find_pr("feat") is None)
fixture(pr_list=ok([]))
h.test_result("find_pr none", prov.find_pr("feat") is None)

# -- open_pr
fixture(pr_create={"code": 0, "stdout": "Creating pull request...\nhttps://github.com/example-org/example-repo/pull/42\n"})
pr = prov.open_pr("feat", "main", "A title", "Body text\nCloses #7")
c = calls()[-1]
argv = c["argv"]
h.test_result("open_pr argv", argv[:2] == ["pr", "create"] and argv[argv.index("--head") + 1] == "feat"
              and argv[argv.index("--base") + 1] == "main" and argv[argv.index("--title") + 1] == "A title"
              and "--body-file" in argv and argv[argv.index("-R") + 1] == SLUG, str(argv))
h.test_result("open_pr body goes through a file", c.get("body_file_text") == "Body text\nCloses #7")
h.test_result("open_pr parses number and url", pr.number == 42 and pr.url.endswith("/pull/42")
              and pr.state == "open", str(pr))
fixture(pr_create={"code": 0, "stdout": "nothing useful\n"})
h.test_result("open_pr with no url is ProviderError", raises(lambda: prov.open_pr("f", "main", "t", "b"), ProviderError) is not None)
fixture(pr_create={"code": 1, "stderr": "a pull request already exists"})
err = raises(lambda: prov.open_pr("f", "main", "t", "b"), ProviderError)
h.test_result("open_pr failure is ProviderError", err is not None and "already exists" in str(err))

# -- pr_state
for raw, want in (("OPEN", "open"), ("MERGED", "merged"), ("CLOSED", "closed")):
    fixture(pr_view=ok({"state": raw}))
    h.test_result("pr_state %s" % raw, prov.pr_state(42) == want)
argv = last_argv()
h.test_result("pr_state argv", argv[:3] == ["pr", "view", "42"] and "--json" in argv
              and argv[argv.index("-R") + 1] == SLUG, str(argv))

# -- merge_pr
fixture(pr_merge={"code": 0, "stdout": ""})
prov.merge_pr(42, "abc123def", "Squash title")
argv = last_argv()
h.test_result("merge argv pins the head and squashes", argv[:3] == ["pr", "merge", "42"] and "--squash" in argv
              and argv[argv.index("--match-head-commit") + 1] == "abc123def"
              and argv[argv.index("--subject") + 1] == "Squash title" and argv[argv.index("-R") + 1] == SLUG,
              str(argv))
h.test_result("merge never passes --admin or force", not any(a in ("--admin", "--force", "-f") for a in argv))
fixture(pr_merge={"code": 1, "stderr": "X Pull request #42 head branch was modified. Review the changes and retry."})
h.test_result("head mismatch maps to BaseMoved", raises(lambda: prov.merge_pr(42, "abc", "t"), BaseMoved) is not None)
fixture(pr_merge={"code": 1, "stderr": "GraphQL: Base branch was modified. Review and try the merge again."})
h.test_result("base modified maps to BaseMoved", raises(lambda: prov.merge_pr(42, "abc", "t"), BaseMoved) is not None)
fixture(pr_merge={"code": 1, "stderr": "GraphQL: Pull request is not mergeable"})
h.test_result("not mergeable maps to BaseMoved", raises(lambda: prov.merge_pr(42, "abc", "t"), BaseMoved) is not None)
fixture(pr_merge={"code": 1, "stderr": "HTTP 403: Resource not accessible by integration"})
err = raises(lambda: prov.merge_pr(42, "abc", "t"), ProviderError)
h.test_result("other failure is ProviderError, not BaseMoved", err is not None and not isinstance(err, BaseMoved)
              and "403" in str(err))

# -- every call carries -R, and nothing else dangerous
h.test_result("every recorded call carried -R owner/name",
              all(c["argv"][c["argv"].index("-R") + 1] == SLUG for c in calls()))

# -- issue_states (#783): one graphql call, partial data used, failure is ProviderError
fixture(api_graphql={"code": 1, "stderr": "Could not resolve to an issue or pull request with the number of 404.",
                     "stdout": json.dumps({"data": {"repository": {
                         "i40": {"state": "CLOSED"}, "i41": {"state": "OPEN"}, "i42": {"state": "MERGED"},
                         "i404": None}}})})
states = prov.issue_states([40, 41, 42, 404, 40])
argv = last_argv()
h.test_result("issue_states maps OPEN/CLOSED/MERGED and omits a number GitHub does not know",
              states == {40: "closed", 41: "open", 42: "closed"}, repr(states))
h.test_result("issue_states makes exactly one gh api graphql call with owner and name variables",
              len(calls()) == 1 and argv[:2] == ["api", "graphql"] and "owner=example-org" in argv
              and "name=example-repo" in argv and "-R" not in argv, repr(argv))
h.test_result("issue_states asks for each number once",
              sum("i40:" in a for a in argv) == 1 and "i404:" in " ".join(argv), repr(argv))
fixture(api_graphql={"code": 0, "stdout": ""})
prov.issue_states([])
h.test_result("issue_states with no numbers makes no call", calls() == [])
fixture(api_graphql={"code": 1, "stderr": "HTTP 401: Bad credentials", "stdout": ""})
err = raises(lambda: prov.issue_states([1]), ProviderError)
h.test_result("issue_states with no usable data raises ProviderError", err is not None and "401" in str(err), repr(err))

# -- add_sub_issue (#944): the child's id, then a POST to the parent's sub_issues
FIXTURE.write_text(json.dumps({"api repos/%s/issues/7" % SLUG: {"code": 0, "stdout": "123456\n"},
                               "api -X": {"code": 0, "stdout": "{}"}}))
LOG.write_text("")
prov.add_sub_issue(3, 7)
got = [c["argv"] for c in calls()]
h.test_result("add_sub_issue looks up the child's id, then posts it to the parent's sub_issues",
              got == [["api", "repos/%s/issues/7" % SLUG, "--jq", ".id"],
                      ["api", "-X", "POST", "repos/%s/issues/3/sub_issues" % SLUG, "-F", "sub_issue_id=123456"]],
              repr(got))
FIXTURE.write_text(json.dumps({"api repos/%s/issues/7" % SLUG: {"code": 0, "stdout": "123456\n"},
                               "api -X": {"code": 1, "stderr": "HTTP 422: already a sub-issue"}}))
err = raises(lambda: prov.add_sub_issue(3, 7), ProviderError)
h.test_result("add_sub_issue: a failed POST is ProviderError", err is not None and "422" in str(err), repr(err))
FIXTURE.write_text(json.dumps({"api repos/%s/issues/7" % SLUG: {"code": 0, "stdout": "null\n"}}))
LOG.write_text("")
err = raises(lambda: prov.add_sub_issue(3, 7), ProviderError)
h.test_result("add_sub_issue: no numeric id is ProviderError and nothing is posted",
              err is not None and len(calls()) == 1, repr(err))

# -- list_followups: one gh issue list search, rows without a readable marker skipped
from scripts.flow3.followup_match import Marker, render_marker  # noqa: E402
MARK = render_marker(Marker(key="abc123abc123", flow="f", pr=None, severity="medium", files=("a.py",)))
fixture(issue_list=ok([{"number": 7, "title": "Marked", "body": "text\n\n" + MARK},
                       {"number": 8, "title": "Names the tag only", "body": "flow3-followup mentioned"},
                       {"number": "9", "title": "bad number", "body": MARK}, "junk"]))
fu = prov.list_followups(20)
argv = last_argv()
h.test_result("list_followups keeps only rows with a readable marker and an integer number",
              [(c.number, c.title) for c in fu] == [(7, "Marked")], repr(fu))
h.test_result("list_followups is one open-issue search for the marker tag with bodies",
              len(calls()) == 1 and argv[:2] == ["issue", "list"] and "--state" in argv
              and argv[argv.index("--state") + 1] == "open"
              and argv[argv.index("--search") + 1] == "flow3-followup in:body"
              and argv[argv.index("--json") + 1] == "number,title,body"
              and argv[argv.index("--limit") + 1] == "20", repr(argv))
fixture(issue_list={"code": 1, "stderr": "boom"})
h.test_result("list_followups failure is ProviderError",
              raises(lambda: prov.list_followups(5), ProviderError) is not None)
fixture(issue_list=ok([]))
h.test_result("list_followups with limit 0 calls nothing", prov.list_followups(0) == [] and calls() == [])

# -- find_tracker and edit_issue_body (#981)
from scripts.flow3 import low_tracker  # noqa: E402
TB = low_tracker.new_body()
fixture(issue_list=ok([{"number": 12, "title": "T", "body": TB}, {"number": 9, "title": "T", "body": "x " + TB},
                       {"number": 5, "title": "names flow3-low-tracker only", "body": "flow3-low-tracker"},
                       {"number": "3", "title": "bad", "body": TB}, "junk"]))
tr = prov.find_tracker()
argv = last_argv()
h.test_result("find_tracker: the lowest-numbered row whose body really carries the tag",
              tr is not None and tr.number == 9, repr(tr))
h.test_result("find_tracker is one open-issue search for the tag, with bodies, limit 20",
              len(calls()) == 1 and argv[:2] == ["issue", "list"] and argv[argv.index("--state") + 1] == "open"
              and argv[argv.index("--search") + 1] == "flow3-low-tracker in:body"
              and argv[argv.index("--json") + 1] == "number,title,body"
              and argv[argv.index("--limit") + 1] == "20", repr(argv))
fixture(issue_list=ok([]))
h.test_result("find_tracker: no rows gives None", prov.find_tracker() is None)
fixture(issue_list={"code": 1, "stderr": "boom"})
h.test_result("find_tracker failure is ProviderError", raises(lambda: prov.find_tracker(), ProviderError) is not None)
BODY = "Body with --body and $(not run) `x`\n- [ ] line"
fixture(issue_edit={"code": 0, "stdout": ""})
prov.edit_issue_body(12, BODY)
c = calls()[-1]
h.test_result("edit_issue_body sends the body on stdin through --body-file -, never as an argument",
              c["argv"][:3] == ["issue", "edit", "12"] and c["argv"][c["argv"].index("--body-file") + 1] == "-"
              and c.get("body_file_text") == BODY and BODY not in c["argv"] and "-R" in c["argv"], repr(c))
fixture(issue_edit={"code": 1, "stderr": "denied"})
err = raises(lambda: prov.edit_issue_body(12, BODY), ProviderError)
h.test_result("edit_issue_body failure is ProviderError with the stderr", err is not None and "denied" in str(err),
              repr(err))

# -- a missing binary
missing = GithubProvider(SLUG, gh_bin=str(TMP / "does-not-exist"))
h.test_result("missing gh is ProviderError", raises(lambda: missing.pr_state(1), ProviderError) is not None)

h.summarize_and_exit()
