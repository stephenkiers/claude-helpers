"""
The merge gate's `Check` section, from the flow's recorded events (#648, #696). Pure: no I/O, no git.

Per kind of check (the ticket's own spec tests, the fast check, the full check) the section prints the newest
result and whether it is for the tree the gate shows, and says in plain words when the full check or the
ticket's own tests have not run on it.
"""
from typing import Any, Dict, List, Mapping, Optional, Sequence

from scripts.testctl import guard as test_guard

# Event kinds that carry a check result.
_RESULT_KINDS = ("check", "check_reused")
# The order the section lists the kinds in.
KINDS = ("tests", "fast", "full")


def kind_of(mode: Any) -> Optional[str]:
    """`tests`, `fast` or `full` for a gate-relevant mode (every `tests*` mode is `tests`), else None."""
    m = str(mode or "")
    if m in ("fast", "full", "tests"):
        return m
    if m.startswith("tests-") and m[len("tests-"):].isdigit():
        return "tests"
    return None


def event_ok(ev: Mapping[str, Any]) -> bool:
    """The event's verdict. A `check_reused` with no `ok` (old records) counts as passed."""
    if ev.get("kind") == "check_reused" and "ok" not in ev:
        return True
    return bool(ev.get("ok"))


def _relevant(events: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    return [ev for ev in events if ev.get("kind") in _RESULT_KINDS and kind_of(ev.get("mode")) is not None]


def _verdict(kind: str, evs: List[Mapping[str, Any]]) -> Dict[str, Any]:
    """
    The newest result of one kind. For `tests`, every group (`tests`, `tests-2`, ...) whose newest run is on
    the same tree as the newest tests event counts: the kind is FAILED if any of them failed.
    """
    newest = evs[-1]
    tree = str(newest.get("tree") or "")
    if kind == "tests":
        per_mode: Dict[str, Mapping[str, Any]] = {}
        for ev in evs:
            if str(ev.get("tree") or "") == tree:
                per_mode[str(ev.get("mode"))] = ev
        group = list(per_mode.values())
    else:
        group = [newest]
    return {"tree": tree, "ok": all(event_ok(ev) for ev in group),
            "reused": any(ev.get("kind") == "check_reused" for ev in group)}


def check_lines(events: Sequence[Mapping[str, Any]], *, has_spec_files: bool, has_tests_command: bool,
                full_command: str) -> List[str]:
    """
    The `Check` section lines. The shown tree is the tree of the newest relevant event (ship runs its check
    last). Returns [] when no relevant event exists, so the screen shows `(nothing recorded)`.
    """
    rel = _relevant(events)
    if not rel:
        return []
    shown = str(rel[-1].get("tree") or "")
    lines: List[str] = []
    full_on_shown = False
    have_tests = False
    for kind in KINDS:
        evs = [ev for ev in rel if kind_of(ev.get("mode")) == kind]
        if not evs:
            continue
        v = _verdict(kind, evs)
        have_tests = have_tests or kind == "tests"
        if kind == "full" and v["tree"] == shown:
            full_on_shown = True
        line = "  %s check %s%s on tree %s" % (kind, "passed" if v["ok"] else "FAILED",
                                              " (recorded result reused)" if v["reused"] else "",
                                              v["tree"][:12] or "(unknown)")
        if v["tree"] != shown:
            line += " (an earlier tree, not the one shown)"
        lines.append(line)
    if not full_on_shown:
        lines.append("  The full check (`%s`) has not run on this tree. It runs when you choose merge, and a red "
                     "stops the merge; a failure leads to a repair and back to the gate." % full_command)
    if not have_tests:
        if not has_spec_files:
            lines.append("  This ticket has no spec tests of its own.")
        elif not has_tests_command:
            lines.append("  The ticket's own tests were not run on their own (no check.tests is set); they ran "
                         "only if the fast check runs them.")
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

