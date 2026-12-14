"""
The merge card's recap: what a human needs before pressing Merge. Built on demand for one flow at its gate.

Reads the flow record and local git refs only. It never fetches or calls GitHub, so every comparison with the
base is "as of the last fetch", and the recap says when that was. Each part fails on its own: a part that cannot
be read becomes a warning, never a silent pass.
"""

import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from scripts.flow3 import gate_checks, mergegate, repoconfig
from scripts.flow3.state import FlowDir

_GIT_TIMEOUT = 20
_MAX_LIST = 40


def _git(cwd: str, *args: str) -> Tuple[int, str]:
    try:
        proc = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, errors="replace",
                              timeout=_GIT_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return proc.returncode, proc.stdout.strip("\n")


def _fetched_at(cwd: str) -> Optional[str]:
    code, common = _git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if code != 0:
        return None
    try:
        mtime = (Path(common) / "FETCH_HEAD").stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(mtime, timezone.utc).isoformat()


def _git_facts(cwd: str, base: str, head: str, issue: int) -> Dict[str, Any]:
    """How the branch stands against origin/<base>. A value git could not give is None."""
    ref = "refs/remotes/origin/%s" % base
    facts: Dict[str, Any] = {"ahead": None, "behind": None, "branched_at": None, "head_at": None,
                             "conflicts": None, "base_commits_naming_issue": [], "files": [],
                             "fetched_at": _fetched_at(cwd)}

    code, out = _git(cwd, "rev-list", "--left-right", "--count", "%s...%s" % (ref, head))
    parts = out.split()
    if code == 0 and len(parts) == 2:
        facts["behind"], facts["ahead"] = int(parts[0]), int(parts[1])

    code, merge_base = _git(cwd, "merge-base", ref, head)
    if code == 0:
        code, when = _git(cwd, "log", "-1", "--format=%cI", merge_base)
        facts["branched_at"] = when if code == 0 else None
    code, when = _git(cwd, "log", "-1", "--format=%cI", head)
    facts["head_at"] = when if code == 0 else None

    # Exit 0 merges cleanly, exit 1 conflicts (tree id, then the conflicted paths). Anything else is unknown.
    code, out = _git(cwd, "merge-tree", "--write-tree", "--name-only", "--no-messages", ref, head)
    if code in (0, 1):
        facts["conflicts"] = [ln for ln in out.splitlines()[1:] if ln] if code == 1 else []

    # Subjects only: a commit body often mentions a follow-up's parent issue without fixing it.
    code, out = _git(cwd, "log", "--format=%h %s", "%s..%s" % (head, ref))
    if code == 0:
        named = re.compile(r"#%d(?!\d)" % issue)
        facts["base_commits_naming_issue"] = [ln for ln in out.splitlines() if named.search(ln)][:5]

    code, out = _git(cwd, "diff", "--numstat", "%s...%s" % (ref, head))
    if code == 0:
        for line in out.splitlines():
            added, removed, path = (line.split("\t", 2) + ["", ""])[:3]
            facts["files"].append({"path": path, "added": added, "removed": removed})
    return facts


def _record_sections(flow: FlowDir, repo: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The gate screen's record-based sections, from the same helpers, so the card and `flow3 gate` agree."""
    ctx: Any = SimpleNamespace(flow=flow, repo=repo)

    def check() -> List[str]:
        # The config only words two of the lines, so an unreadable one must not hide the recorded results.
        try:
            cfg = repoconfig.load(Path(str(flow.get("repo_root"))))
            has_tests, full_command = repoconfig.has_tests(cfg), cfg.check_full
        except repoconfig.ConfigError:
            has_tests, full_command = True, "the full check"
        return gate_checks.check_lines(flow.events(), has_spec_files=bool(flow.data("spec_tests").get("files")),
                                       has_tests_command=has_tests, full_command=full_command)

    parts = (("What changed", lambda: mergegate._plan_units(ctx)),
             ("Check", check),
             ("Conflicts settled when the base branch was merged in", lambda: mergegate._base_conflicts(ctx)),
             ("Review findings", lambda: mergegate._findings(ctx)),
             ("Deferred, with reasons", lambda: mergegate._deferred(ctx)),
             ("Measurements not run", lambda: mergegate._measurements(ctx)),
             ("Existing tests edited without asking you", lambda: mergegate._test_edits(ctx)),
             ("Decided by the panel", lambda: mergegate._panel_decided(ctx)[1]),
             ("Decisions made without you", lambda: mergegate._decisions(ctx)))
    sections: List[Dict[str, Any]] = []
    errors: List[str] = []
    for title, build in parts:
        try:
            lines = build()
        except Exception as exc:  # one bad record must not hide the rest
            errors.append("Could not read '%s': %s" % (title, type(exc).__name__))
            continue
        if lines:
            sections.append({"title": title, "lines": [ln.strip() for ln in lines]})
    return sections, errors


def _verdict(facts: Dict[str, Any], base: str, issue: int, sections: List[Dict[str, Any]],
             head: str, shipped: str) -> Tuple[str, List[str]]:
    """(level, warnings). `danger`: do not merge without looking. `warn`: read first. `ok`: nothing found."""
    danger: List[str] = []
    warn: List[str] = []
    named = facts["base_commits_naming_issue"]
    if named:
        danger.append("%s already has a commit naming #%d, so this may already be fixed: %s"
                      % (base, issue, "; ".join(named)))
    conflicts = facts["conflicts"]
    if conflicts:
        danger.append("Conflicts with %s in: %s" % (base, ", ".join(conflicts[:_MAX_LIST])))
    elif conflicts is None:
        warn.append("Could not test whether this branch merges cleanly with %s." % base)
    if facts["behind"] is None:
        warn.append("Could not compare the branch with origin/%s." % base)
    if shipped and head and not head.startswith(shipped):
        warn.append("The branch moved since it was shipped (%s, now %s). Resume it in flow3 to re-ship and "
                    "ask again." % (shipped[:7], head[:7]))
    for section in sections:
        if section["title"] == "Review findings":
            lines = section["lines"]
            for i, line in enumerate(lines):
                if line.startswith("Open ("):  # the header, then one "- id (title): why" line per finding
                    found = []
                    for item in lines[i + 1:]:
                        if not item.startswith("- "):
                            break
                        found.append(item[2:])
                    warn.append("Review findings left unfixed: " + "; ".join(found) if found else line)
        if section["title"] == "Check":
            warn += [ln for ln in section["lines"] if "FAILED" in ln]
    return ("danger" if danger else "warn" if warn else "ok"), danger + warn


def build(flow: FlowDir, repo: str) -> Dict[str, Any]:
    """The recap for one flow. The caller has validated that the flow folder exists."""
    issue = int(flow.get("issue") or 0)
    base = str(flow.get("base") or "main")
    ship = flow.data("ship")
    shipped = str(ship.get("head") or "")
    cwd = str(flow.get("worktree") or "")
    head = ""
    if cwd and Path(cwd).is_dir():
        code, out = _git(cwd, "rev-parse", "HEAD")
        head = out if code == 0 else ""
    else:
        cwd = str(flow.get("repo_root") or "")
    head = head or shipped
    facts = _git_facts(cwd, base, head, issue) if cwd and head else {
        "ahead": None, "behind": None, "branched_at": None, "head_at": None, "conflicts": None,
        "base_commits_naming_issue": [], "files": [], "fetched_at": None}
    sections, errors = _record_sections(flow, repo)
    level, warnings = _verdict(facts, base, issue, sections, head, shipped)
    if errors:
        level = "warn" if level == "ok" else level
        warnings += errors
    try:
        cost: Optional[float] = round(flow.total_cost(), 2)
    except Exception:
        cost = None
    url = str(ship.get("url") or "")
    return {"level": level, "warnings": warnings, "base": base, "head": head, "facts": facts,
            "sections": sections, "cost_usd": cost, "pr_url": url if url.startswith("https://") else None}
