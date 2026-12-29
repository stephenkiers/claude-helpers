"""
The merge gate's `Check` section (#648, #696, #1166). Pure: no I/O, no git.

The shown tree is the tree of the pull request's head, which the caller passes in. Per kind of check (the
ticket's own tests, the fast check, the full check) the section prints exactly one of `passed`, `FAILED` or
`not run on this tree`. A result on another tree is only extra information, labelled as earlier. Ship's evidence
record (`gate_checks` in the flow data) is read first, then the events, which are all an older flow has.
"""
from typing import Any, Dict, List, Mapping, Optional, Sequence

from scripts.testctl import guard as test_guard

# Event kinds that carry a check result.
_RESULT_KINDS = ("check", "check_reused")
# The order the section lists the kinds in.
KINDS = ("tests", "fast", "full")
# How the line that says the full suite has not passed on the shown tree begins.
BANNER = "NOT TESTED:"


def kind_of(mode: Any) -> Optional[str]:
    """`tests`, `fast` or `full` for a gate-relevant mode (every `tests*` mode is `tests`), else None."""
    m = str(mode or "")
    if m in ("fast", "full", "tests"):
        return m
    if m.startswith("tests-") and m[len("tests-"):].isdigit():
        return "tests"
    return None


def event_ok(ev: Mapping[str, Any]) -> Optional[bool]:
    """The event's verdict. None for a `check_reused` with no `ok` (old records): nothing proves that it passed."""
    if ev.get("kind") == "check_reused" and "ok" not in ev:
        return None
    return bool(ev.get("ok"))


def _relevant(events: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """The gate's check results that carry a verdict and name the tree they ran on."""
    return [ev for ev in events if ev.get("kind") in _RESULT_KINDS and kind_of(ev.get("mode")) is not None
            and event_ok(ev) is not None and ev.get("tree")]


def _verdict(kind: str, evs: Sequence[Mapping[str, Any]], tree: str) -> Optional[Dict[str, Any]]:
    """
    The recorded result of one kind on `tree`, or None. For `tests`, the newest run of every group (`tests`,
    `tests-2`, ...) counts: the kind is FAILED if any of them failed.
    """
    per_mode: Dict[str, Mapping[str, Any]] = {}
    for ev in evs:
        if kind_of(ev.get("mode")) == kind and str(ev.get("tree")) == tree:
            per_mode[str(ev.get("mode"))] = ev
    if not per_mode:
        return None
    return {"tree": tree, "ok": all(event_ok(ev) for ev in per_mode.values()),
            "reused": any(ev.get("kind") == "check_reused" for ev in per_mode.values())}


def _evidence_checks(evidence: Optional[Mapping[str, Any]]) -> Dict[str, Mapping[str, Any]]:
    checks = evidence.get("checks") if isinstance(evidence, Mapping) else None
    return {str(k): v for k, v in checks.items() if isinstance(v, Mapping)} if isinstance(checks, Mapping) else {}


def _from_evidence(checks: Mapping[str, Mapping[str, Any]], kind: str, tree: str) -> Optional[Dict[str, Any]]:
    entry = checks.get(kind)
    if entry is None or str(entry.get("tree") or "") != tree or not isinstance(entry.get("ok"), bool):
        return None
    return {"tree": tree, "ok": entry["ok"], "reused": bool(entry.get("reused"))}


def _earlier(kind: str, evs: Sequence[Mapping[str, Any]], shown: str) -> str:
    """The newest result of the kind on another tree, as extra information. Never says FAILED: it is not this tree's."""
    for ev in reversed(evs):
        tree = str(ev.get("tree"))
        if kind_of(ev.get("mode")) == kind and tree != shown:
            v = _verdict(kind, evs, tree)
            return "; on an earlier tree, %s, it %s" % (tree[:12], "passed" if v and v["ok"] else "failed")
    return ""


def _banner(full: Optional[Mapping[str, Any]], full_command: str) -> List[str]:
    if full is None:
        return ["  %s the full suite (`%s`) has not passed on this tree. It runs when you choose merge, and a failure "
                "means no merge; it leads to a repair and back to the gate." % (BANNER, full_command)]
    if not full["ok"]:
        return ["  %s the full suite (`%s`) FAILED on this tree. Its result decides when you choose merge, and a "
                "failure means no merge; it leads to a repair and back to the gate." % (BANNER, full_command)]
    return []


def check_lines(events: Sequence[Mapping[str, Any]], *, shown_tree: str, evidence: Optional[Mapping[str, Any]] = None,
                has_spec_files: bool, has_tests_command: bool, full_command: str) -> List[str]:
    """
    The `Check` section lines for `shown_tree`, the tree of the pull request's head ("" when it could not be
    read, and then no result counts as its own). `evidence` is ship's `gate_checks` record, absent on a flow
    that shipped before it existed. The first line is the NOT TESTED banner until the full suite passed on the tree.
    """
    evs = _relevant(events)
    recorded = _evidence_checks(evidence)
    found: Dict[str, Optional[Dict[str, Any]]] = {}
    for kind in KINDS:
        found[kind] = (_from_evidence(recorded, kind, shown_tree) or _verdict(kind, evs, shown_tree)
                       if shown_tree else None)
    lines = _banner(found["full"], full_command)
    if not shown_tree:
        lines.append("  The tree of the pull request's head could not be read, so no recorded result is matched to it.")
    own_tests = has_spec_files or "tests" in recorded or any(kind_of(ev.get("mode")) == "tests" for ev in evs)
    for kind in KINDS:
        v = found[kind]
        if v is not None:
            lines.append("  %s check %s%s on tree %s" % (kind, "passed" if v["ok"] else "FAILED",
                                                       " (recorded result reused)" if v["reused"] else "",
                                                       shown_tree[:12]))
        elif kind != "tests" or own_tests:
            lines.append("  %s check not run on this tree%s" % (kind, _earlier(kind, evs, shown_tree)))
    if not own_tests:
        lines.append("  This ticket has no spec tests of its own.")
    elif found["tests"] is None and not has_tests_command:
        lines.append("  The ticket's own tests were not run on their own, because check.tests is not set.")
    collect = recorded.get("collect")
    if collect is not None and shown_tree and str(collect.get("tree") or "") == shown_tree and collect.get("ok") is not True:
        lines.append("  Does the full suite run the ticket's test files: %s" % " ".join(
            str(collect.get("summary") or "could not check").split()))
    return lines


def test_guard_lines(report: Optional[Mapping[str, Any]], error: str = "") -> List[str]:
    """
    The `Tests added (inform only)` section from a guard report (scripts/testctl/guard.py). With no report, one
    line naming why the guard did not run. Never a stop: the gate shows the numbers and the human decides.
    """
    if report is None:
        reason = " ".join(str(error).split()) or "no report"
        return ["  test guard: unavailable (%s)" % reason[:200]]
    return ["  " + line for line in test_guard.render(report)]

