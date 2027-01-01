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

from scripts.flow3 import finding_summary, gate_checks, inbox, mainsweep, mergegate, mustdo, repoconfig, repair_record, signoff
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
        # The same lines as the gate screen, banner included, so the card and the gate never disagree.
        return mergegate.check_section(flow, repo=repo, has_tests_command=has_tests, full_command=full_command)

    parts = (("What changed", lambda: mergegate._plan_units(ctx)),
             ("Check", check),
             ("Conflicts settled when the base branch was merged in", lambda: mergegate._base_conflicts(ctx)),
             ("Must-do list", lambda: mustdo.lines(flow)),
             ("Fixed by the review", lambda: _fixed(flow)),
             ("Deferred, with reasons", lambda: mergegate._deferred(ctx)),
             ("Measurements not run", lambda: mergegate._measurements(ctx)),
             ("Existing tests edited without asking you", lambda: mergegate._test_edits(ctx)),
             ("Files added to a worker's list without asking", lambda: mergegate._widened(ctx)),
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


def _fixed(flow: FlowDir) -> List[str]:
    """One line per finding a fix round fixed."""
    titles = {str(f.get("id")): str(f.get("title") or "")
              for r in flow.data("review").get("rounds") or [] for f in r.get("findings") or []}
    lines = [titles.get(str(i)) or str(i) for r in flow.data("fix").get("rounds") or [] for i in r.get("fixed") or []]
    auto = sorted({str(p) for r in flow.data("fix").get("rounds") or [] for p in r.get("spec_auto_edited") or []})
    if auto:
        lines.append("Spec test files a fixer edited under an automatic release: " + ", ".join(auto))
    return lines + mergegate.approved_spec_edits(flow.data("fix").get("rounds") or [])


def _unfixed(flow: FlowDir) -> Dict[str, Any]:
    """The open findings, and their plain-words grouping when there is one for exactly this set."""
    items = finding_summary.still_open(flow)
    return {"problems": finding_summary.problems(flow, items),
            "items": [{"id": i["id"], "title": i["title"] or i["id"], "copies": i["copies"], "asked": i["asked"],
                       "tried": bool(i["why"]),
                       "why": "" if i["why"] == finding_summary.GENERIC_REASON else i["why"]} for i in items]}


def _verdict(facts: Dict[str, Any], base: str, issue: int, sections: List[Dict[str, Any]],
             head: str, shipped: str, unsigned: int = 0, repaired: str = "") -> Tuple[str, List[str]]:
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
    if shipped and head and head != repaired and not head.startswith(shipped):  # a shown repair is expected
        warn.append("The branch moved since it was shipped (%s, now %s). Resume it in flow3 to re-ship and "
                    "ask again." % (shipped[:7], head[:7]))
    for section in sections:
        if section["title"] == "Check":
            for ln in section["lines"]:
                if ln.startswith(gate_checks.BANNER):  # the banner says the suite has not passed; it is not a warning
                    continue
                if ("FAILED" in ln or "tests check not run on this tree" in ln or "was not reviewed" in ln
                        or mergegate.CHECK_UNREADABLE in ln):
                    warn.append(ln)
        if section["title"] == "Must-do list":
            still = [ln for ln in section["lines"] if ln.startswith("- OPEN:")]
            if still:
                warn.append("%d must-do item%s still open." % (len(still), "" if len(still) == 1 else "s"))
    if unsigned:
        warn.append("%d issue%s for your yes." % (unsigned, " waits" if unsigned == 1 else "s wait"))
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
    followups: List[Dict[str, Any]] = []
    try:
        followups = signoff.public_rows(flow)
    except Exception as exc:  # flow3 refuses the merge while any is open, so an unread list is said out loud
        errors.append("Could not read the issues waiting for your yes: %s" % type(exc).__name__)
    try:
        repaired = repair_record.repaired_head(flow)
    except Exception:  # an unreadable record keeps the "branch moved" warning
        repaired = ""
    level, warnings = _verdict(facts, base, issue, sections, head, shipped, len(followups), repaired)
    unfixed: Dict[str, Any] = {"problems": [], "items": []}
    try:
        unfixed = _unfixed(flow)
    except Exception as exc:  # said out loud: an unread list must never look like an empty one
        errors.append("Could not read the unfixed review findings: %s" % type(exc).__name__)
    if unfixed["items"] and level == "ok":
        level = "warn"
    if errors:
        level = "warn" if level == "ok" else level
        warnings += errors
    repair, main_frozen = _repair_and_freeze(flow, cwd)  # main_frozen has its own field, not also a warning
    if repair or main_frozen:
        level = "warn" if level == "ok" else level  # never lowers a level
    try:
        cost: Optional[float] = round(flow.total_cost(), 2)
    except Exception:
        cost = None
    url = str(ship.get("url") or "")
    return {"level": level, "warnings": warnings, "base": base, "head": head, "facts": facts,
            "sections": sections, "unfixed": unfixed, "followups": followups, "repair": repair,
            "main_frozen": main_frozen,
            "waited_on_by": inbox.waited_on_by({"repo": repo, "issue": issue}), "cost_usd": cost, "pr_url": url if url.startswith("https://") else None}


def _repair_and_freeze(flow: FlowDir, cwd: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """The merge repair view (None unless a repair ran) and the frozen-main line (None unless main is red).
    A state that cannot be read gives None and never breaks the card."""
    repo_root = str(flow.get("repo_root") or "")
    cfg: Any = None
    try:
        cfg = repoconfig.load(Path(repo_root))
    except Exception:
        cfg = None
    repair: Optional[Dict[str, Any]] = None
    try:
        if cfg is not None and cwd:
            repair = repair_record.view(flow, Path(cwd), cfg)
    except Exception:
        repair = None
    main_frozen: Optional[str] = None
    try:
        every = int(getattr(cfg, "check_sweep_every", mainsweep.DEFAULT_EVERY)) if cfg is not None else mainsweep.DEFAULT_EVERY
        red = mainsweep.current_red(Path(repo_root), every) if repo_root else None
        if red is not None:
            main_frozen = mainsweep.fix_line(red)
            if str(red.get("fix_ticket") or "") == str(flow.get("issue") or ""):
                main_frozen += " This ticket is marked as the fix, so it may merge."
    except Exception:
        main_frozen = None
    return repair, main_frozen
