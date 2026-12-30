#!/usr/bin/env python3
"""Which repos the Mac alert and `flow3 inbox` leave out (#1508): tower_view.repo_filter, and the inbox itself."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-view-filters-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for sub in ("userhome", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli  # noqa: E402
from scripts.flow3.tower_view import default_filter, repo_filter  # noqa: E402

h = Harness("flow3 follows Tower's Default filter")
TOWER = TMP / "tower"
VIEW, VIEWS = TOWER / "view.json", TOWER / "views.json"


def default_repos(repos, version=1):
    VIEWS.write_text(json.dumps({"version": version, "filters": [{**default_filter(), "repos": repos}]}))


def hidden():
    f = repo_filter()
    return f.source, [r for r in ("alpha", "beta", "never-seen") if r in f]


VIEW.write_text(json.dumps({"repos": {"alpha": {"shown": True}, "beta": {"shown": False}}}))
h.test_result("with no views.json, view.json's mutes count", hidden() == ("view", ["beta"]), repr(hidden()))
default_repos(["alpha"])
h.test_result("a Default list hides every other repo", hidden() == ("views", ["beta", "never-seen"]), repr(hidden()))
default_repos([])
h.test_result("an empty Default list hides every repo", hidden() == ("views", ["alpha", "beta", "never-seen"]),
              repr(hidden()))
default_repos(None)
h.test_result("Default with all repos hides nothing, whatever view.json mutes", hidden() == ("views", []),
              repr(hidden()))
default_repos(["alpha"], version=2)
h.test_result("a newer file hides nothing", hidden() == ("unreadable", []), repr(hidden()))
VIEWS.write_text("{")
h.test_result("an unreadable file hides nothing", hidden() == ("unreadable", []), repr(hidden()))
h.test_result("and says why it cannot be used", (repo_filter().error or "").startswith("not valid JSON"),
              repr(repo_filter()))

# ---- flow3 inbox ----
for repo in ("alpha", "beta"):
    flow = TMP / "flow3" / repo / "1-a-stop"
    flow.mkdir(parents=True)
    (flow / "state.json").write_text(json.dumps({
        "version": 1, "repo": repo, "issue": 1, "title": "Stop in %s" % repo, "created": "2026-03-01T00:00:00+00:00",
        "flow": {"stage": "implement", "status": "stopped", "review_round": 0, "sendbacks": 0, "stop": None},
        "data": {}}))
    (flow / "events.jsonl").write_text(json.dumps({"ts": "2026-03-10T10:14:00+00:00", "kind": "stop"}) + "\n")
    (flow / "stop.json").write_text(json.dumps({
        "cls": "runner", "reason": "the call failed", "stage": "implement", "evidence": "exit 1", "tried": [],
        "resume_command": "python3 -m scripts.flow3 resume x 1"}))


def inbox(*argv, err=None):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out if err is None else err):
        rc = cli.main(["inbox", *argv])
    return rc, out.getvalue()


LINE = "Not in Tower's Default filter, not listed: beta. Use --repo NAME to see one."
default_repos(["alpha"])
rc, text = inbox()
h.test_result("the inbox lists only the Default filter's repos, and says what it left out",
              rc == 0 and "Stop in alpha" in text and "Stop in beta" not in text
              and text.splitlines().count(LINE) == 1, text)
rc, text = inbox("--repo", "beta")
h.test_result("--repo still lists a repo outside the Default filter",
              rc == 0 and "Stop in beta" in text and "not listed" not in text, text)
good = VIEWS.read_text()
default_repos(["alpha"], version=2)
UNUSED = "Tower's saved filters can't be used (version 2, this Tower reads up to version 1), so no repo is hidden."
rc, text = inbox()
h.test_result("a filters file that cannot be used hides nothing, and the inbox says so once",
              rc == 0 and "Stop in beta" in text and text.splitlines().count(UNUSED) == 1, text)
err = io.StringIO()
rc, text = inbox("--json", err=err)
h.test_result("with --json that line is on stderr and stdout is still JSON",
              isinstance(json.loads(text), dict) and err.getvalue().splitlines() == [UNUSED], err.getvalue())
h.test_result("--repo does not mention the filters", UNUSED not in inbox("--repo", "beta")[1])
VIEWS.write_text(good)
h.test_result("a usable file gives no such line", "can't be used" not in inbox()[1])
with_filter = json.loads(inbox("--json")[1])
VIEWS.unlink()
without = json.loads(inbox("--json")[1])
h.test_result("--json has the same keys with and without a filter, and names beta in both",
              sorted(with_filter) == sorted(without) and with_filter["hidden_repos"] == without["hidden_repos"] == ["beta"],
              repr(with_filter["hidden_repos"]))
rc, text = inbox()
h.test_result("with no views.json the inbox keeps its old line",
              "Hidden in Tower, not listed: beta. Use --repo NAME to see one." in text, text)
h.summarize_and_exit()
