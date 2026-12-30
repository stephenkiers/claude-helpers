"""
The merge gate's `Check` section (#648, #696, #1166). Pure: no I/O, no git.

The shown tree is the tree of the pull request's head, which the caller passes in. Per kind of check (the
ticket's own tests, the fast check, the full check) the section prints exactly one of `passed`, `FAILED` or
`not run on this tree`, judged against the shown tree. A result on another tree is only extra information,
labelled as earlier. The ticket's own tests take their verdict only from the ticket-test record. Ship's evidence
record (`gate_checks` in the flow data) is used only when no event gives a verdict for the shown tree; events on
the shown tree are read first, and an older flow, which has only events, is covered by that same order.
"""
from typing import Any, Dict, List, Mapping, Optional, Sequence

from scripts.testctl import guard as test_guard

# Event kinds that carry a check result.
_RESULT_KINDS = ("check", "check_reused")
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


def event_ok(event: Mapping[str, Any]) -> Optional[bool]:
    """
    The event's verdict: True or False from its `ok`. None when the event has no `ok` (not run, so not a pass).
    A reused event with `ok` False is a red (False).
    """
    if event.get("ok") is None:
        return None
    return bool(event.get("ok"))


def _relevant(events: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    return [ev for ev in events if ev.get("kind") in _RESULT_KINDS and kind_of(ev.get("mode")) is not None]


def _newest(kind: str, evs: Sequence[Mapping[str, Any]], shown: str, command: str = "") -> Optional[Dict[str, Any]]:
    """
    The newest event of `kind` on the shown tree that carries a verdict, or None. When `command` is given, an event
    whose recorded `command` is present and differs from it is skipped; events with no command still count.
    """
    if not shown:
        return None
    for ev in reversed(evs):
        if kind_of(ev.get("mode")) != kind or str(ev.get("tree") or "") != shown:
            continue
        ev_command = str(ev.get("command") or "")
        if command and ev_command and ev_command != command:
            continue
        ok = event_ok(ev)
        if ok is None:
            continue
        return {"tree": shown, "ok": ok, "reused": ev.get("kind") == "check_reused"}
    return None


def _evidence_matches(evidence: Mapping[str, Any], shown: str) -> bool:
    return bool(shown) and str(evidence.get("tree") or "") == shown


def _from_evidence(evidence: Mapping[str, Any], kind: str, shown: str) -> Optional[Dict[str, Any]]:
    """The evidence record's verdict for `kind`, when the record is for the shown tree."""
    if not _evidence_matches(evidence, shown):
        return None
    checks = evidence.get("checks")
    entry = checks.get(kind) if isinstance(checks, Mapping) else None
    if not isinstance(entry, Mapping) or not isinstance(entry.get("ok"), bool):
        return None
    return {"tree": shown, "ok": entry["ok"], "reused": bool(entry.get("reused"))}


def _earlier(kind: str, evs: Sequence[Mapping[str, Any]], shown: str) -> str:
    """The newest verdict of the kind on another tree, as extra information. Never a verdict on the shown tree."""
    for ev in reversed(evs):
        tree = str(ev.get("tree") or "")
        if kind_of(ev.get("mode")) != kind or not tree or tree == shown or event_ok(ev) is None:
            continue
        return "; on an earlier tree, %s, it was %s" % (tree[:12], "green" if event_ok(ev) else "red")
    return ""


def _banner(full: Optional[Mapping[str, Any]], full_command: str) -> List[str]:
    if full is None:
        return ["  %s the full suite (`%s`) has no green result on this tree. It must pass right before merging; a "
                "failure means no merge and goes back to the gate." % (BANNER, full_command)]
    if not full["ok"]:
        return ["  %s the full suite (`%s`) FAILED on this tree. It must pass right before merging; a failure "
                "means no merge and goes back to the gate." % (BANNER, full_command)]
    return []


def _collection_lines(evidence: Mapping[str, Any], shown: str) -> List[str]:
    """The collection row, and the notes on base sync and ship's fixer, from the evidence for the shown tree."""
    if not _evidence_matches(evidence, shown):
        return []
    lines: List[str] = []
    checks = evidence.get("checks")
    collect = checks.get("collect") if isinstance(checks, Mapping) else None
    if isinstance(collect, Mapping):
        summary = " ".join(str(collect.get("summary") or "").split())
        if collect.get("ok") is True:
            lines.append("  collection: all of the ticket's test files were collected")
        elif collect.get("ok") is False:
            uncollected = [str(f) for f in (evidence.get("uncollected") or [])]
            detail = ", ".join(uncollected) or summary or "not known which"
            lines.append("  collection: files not collected: %s" % detail)
        else:
            lines.append("  collection: could not be checked%s" % (": " + summary if summary else ""))
    if evidence.get("base_synced") is False:
        lines.append("  the branch was not synced with its base when this was checked")
    ship_fix = evidence.get("ship_fix")
    if isinstance(ship_fix, Mapping):
        files = ", ".join(str(f) for f in (ship_fix.get("files") or [])) or "(no files named)"
        lines.append("  at ship a fixer changed these files to make the ticket's tests pass (%s); "
                     "that change was not reviewed" % files)
    return lines


def check_lines(events: Sequence[Mapping[str, Any]], *, shown_tree: str, evidence: Mapping[str, Any],
                ticket_tests: Mapping[str, Any], full_on_record: bool, has_spec_files: bool,
                has_tests_command: bool, full_command: str) -> List[str]:
    """
    The `Check` section lines for `shown_tree`, the tree of the pull request's head ("" when it could not be
    read, and then no result counts as its own). `evidence` is ship's `gate_checks` record ({} on a flow that
    shipped before it existed). `ticket_tests` is {"trees": {tree: {"ok", "files", "command"}}}. The first line
    is the NOT TESTED banner until the full suite has passed on the shown tree.
    """
    ev_record: Mapping[str, Any] = evidence if isinstance(evidence, Mapping) else {}
    trees = ticket_tests.get("trees") if isinstance(ticket_tests, Mapping) else None
    trees = trees if isinstance(trees, Mapping) else {}
    evs = _relevant(events)

    tests_entry = trees.get(shown_tree) if shown_tree else None
    tests_ok = tests_entry.get("ok") if isinstance(tests_entry, Mapping) else None
    tests_ok = tests_ok if isinstance(tests_ok, bool) else None

    found: Dict[str, Optional[Dict[str, Any]]] = {}
    for kind in ("fast", "full"):
        v = (_newest(kind, evs, shown_tree, full_command if kind == "full" else "")
             or _from_evidence(ev_record, kind, shown_tree))
        if v is None and kind == "full" and full_on_record and shown_tree:
            v = {"tree": shown_tree, "ok": True, "reused": True}
        found[kind] = v

    lines = _banner(found["full"], full_command)
    if not shown_tree:
        lines.append("  The tree of the pull request's head could not be read, so no recorded result is matched to it.")

    own_tests = has_spec_files or bool(trees)
    if own_tests:
        if tests_ok is not None:
            # The verdict is the ticket-test record's; ship's evidence only says it was reused or skipped.
            mine = _from_evidence(ev_record, "tests", shown_tree) if tests_ok else None
            note = ""
            if mine is not None:
                skipped = ev_record["checks"]["tests"].get("skipped_files") or []
                if skipped:
                    note = "; skipped, so their tests did not run: %s" % ", ".join(str(f) for f in skipped)
            lines.append("  tests check %s%s on tree %s%s" % (
                "passed" if tests_ok else "FAILED",
                " (recorded result reused)" if mine is not None and mine["reused"] else "", shown_tree[:12], note))
        else:
            lines.append("  tests check not run on this tree")

    for kind in ("fast", "full"):
        v = found[kind]
        if v is not None:
            lines.append("  %s check %s%s on tree %s" % (kind, "passed" if v["ok"] else "FAILED",
                                                       " (recorded result reused)" if v["reused"] else "",
                                                       shown_tree[:12]))
            continue
        skipped = ""
        if kind == "fast" and _evidence_matches(ev_record, shown_tree):
            checks = ev_record.get("checks")
            entry = checks.get("fast") if isinstance(checks, Mapping) else None
            if isinstance(entry, Mapping) and entry.get("ok") is None and entry.get("skipped"):
                skipped = " (skipped: %s)" % " ".join(str(entry.get("skipped")).split())
        lines.append("  %s check not run on this tree%s%s" % (kind, skipped, _earlier(kind, evs, shown_tree)))

    if not own_tests:
        lines.append("  This ticket has no spec tests of its own.")
    elif tests_ok is None and not has_tests_command:
        lines.append("  The ticket's own tests were not run on their own, because check.tests is not set.")

    lines.extend(_collection_lines(ev_record, shown_tree))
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
