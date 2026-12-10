#!/usr/bin/env python3
"""Tests for expert-review-status.py flow-review reporting (flowReviews) and the command docs."""

import json
import os
import re
import subprocess
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _test_harness import Harness, REPO_ROOT  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

SCRIPT = REPO_ROOT / "scripts" / "expert-review-status.py"
REVIEW_DOC = REPO_ROOT / "docs" / "v3" / "e2e" / "cmd-1-add-char-count" / "steps" / "05-review.md"
BRANCH = "flow3/653-x"
OLD_KEYS = ["reviewed", "current", "dirty", "lastRun", "commit", "branch", "reviewDir",
            "reviewers", "findings"]

h = Harness("expert-review-status flow reviews")


def git(cwd, *args):
    r = subprocess.run(
        ["git", "-c", "user.email=t@t.local", "-c", "user.name=T", *args],
        cwd=str(cwd), check=True, capture_output=True, text=True)
    return r.stdout.strip()


def tmpdir():
    return Path(temp_dir(prefix="ersf-")).resolve()


def make_repo():
    d = tmpdir()
    git(d, "init", "-q")
    git(d, "checkout", "-q", "-b", BRANCH)
    git(d, "commit", "-q", "--allow-empty", "-m", "base")
    return d


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def add_flow3(f3, repo, name="653-x", state_text=None):
    state = {"version": 1, "repo": "r", "issue": 653, "slug": "x", "worktree": str(repo),
             "branch": BRANCH, "repo_root": str(repo),
             "flow": {"stage": "review", "status": "paused"}}
    d = f3 / "r" / name
    write(d / "state.json", state_text if state_text is not None else json.dumps(state))
    write(d / "steps" / "05-review.md", REVIEW_DOC.read_text())
    return d


def run_status(repo, home, f3):
    env = dict(os.environ, HOME=str(home), FLOW3_HOME=str(f3))
    return subprocess.run([sys.executable, str(SCRIPT), "--json"], cwd=str(repo), env=env,
                          capture_output=True, text=True)


def check(name, fn):
    try:
        ok, msg = fn()
    except Exception:
        ok, msg = False, traceback.format_exc(limit=3)
    h.test_result(name, ok, msg)


def t14_paused_flow():
    repo, home, f3 = make_repo(), tmpdir(), tmpdir()
    add_flow3(f3, repo)
    r = run_status(repo, home, f3)
    data = json.loads(r.stdout)
    ok = (r.returncode == 1 and data["reviewed"] is False and data["current"] is False
          and isinstance(data.get("flowReviews"), list) and len(data["flowReviews"]) > 0)
    return ok, repr((r.returncode, r.stdout, r.stderr))


def t14_no_flows():
    repo, home, f3 = make_repo(), tmpdir(), tmpdir() / "missing"
    r = run_status(repo, home, f3)
    data = json.loads(r.stdout)
    ok = data.get("flowReviews") == [] and all(k in data for k in OLD_KEYS)
    return ok, repr(r.stdout)


def t15_cached_current_with_flow():
    repo, home, f3 = make_repo(), tmpdir(), tmpdir()
    add_flow3(f3, repo)
    short = git(repo, "rev-parse", "--short", "HEAD")
    write(repo / ".claude" / "github-cache.json", json.dumps(
        {"review": {"branch": BRANCH.replace("/", "-"), "lastRun": "2026-12-01T10:00:00Z",
                    "commit": short, "reviewDir": "/abs/rd", "reviewers": [], "findings": {}}}))
    r = run_status(repo, home, f3)
    data = json.loads(r.stdout)
    ok = (r.returncode == 0 and data["reviewed"] is True and data["current"] is True
          and len(data.get("flowReviews", [])) > 0)
    return ok, repr((r.returncode, r.stdout, r.stderr))


def t15_malformed_state():
    repo, home, f3 = make_repo(), tmpdir(), tmpdir()
    add_flow3(f3, repo, name="653-bad", state_text="{not json")
    good = add_flow3(f3, repo, name="653-good")
    r = run_status(repo, home, f3)
    data = json.loads(r.stdout)
    flows = data.get("flowReviews")
    ok = (r.returncode in (0, 1) and "Traceback" not in r.stderr and isinstance(flows, list)
          and len(flows) == 1 and Path(flows[0].get("flowDir", "")) == good)
    return ok, repr((r.returncode, r.stdout, r.stderr))


def prior_review_section():
    text = (REPO_ROOT / "commands" / "expert-review.md").read_text()
    start = text.index("**Prior-review fast-path:**")
    end = text.find("\n## ", start)
    return text[start:end if end != -1 else len(text)]


def t16_command_doc():
    sec = prior_review_section()
    guard = (r'if \[ -z "\$\{FLOW_DIR:-\}" \]; then\s*\n\s*'
             r"printf '%s' \"\$STATUS_JSON\" \| jq -r '\(\.flowReviews // \[\]\)\[\]\.banner\[\]'")
    ok = re.search(guard, sec) is not None
    return ok, "guarded banner jq call (if [ -z \"${FLOW_DIR:-}\" ] ... .flowReviews // [] ... .banner[]) missing in prior-review section"


def t16_flow_reference_gate():
    text = (REPO_ROOT / "prompts" / "flow-reference.md").read_text()
    start = text.index("\n## Resolve FLOW_DIR\n") + 1
    block = text[start:]
    # Each case arm that assigns FLOW_DIR: capture its whole line and its pattern list.
    arms = list(re.finditer(r"^[ \t]*([^\n)]*)\)[ \t]*FLOW_DIR=[^\n]*", block, re.M))
    ok = (len(arms) > 0
          and all(a.group(1) == "running|awaiting" for a in arms)
          and all("paused" not in a.group(0) for a in arms))
    return ok, "FLOW_DIR case arms: %r" % [a.group(0).strip() for a in arms]


check("T14 paused flow3 review is reported, exit 1", t14_paused_flow)
check("T14 no flow trees -> [] and old keys intact", t14_no_flows)
check("T15 cached current+clean still exits 0 with flow review", t15_cached_current_with_flow)
check("T15 malformed flow3 state.json is tolerated", t15_malformed_state)
check("T16 expert-review.md references flowReviews and .banner[]", t16_command_doc)
check("T16 flow-reference Resolve block still gates on running|awaiting", t16_flow_reference_gate)

h.summarize_and_exit()
