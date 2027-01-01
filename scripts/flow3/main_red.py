"""
While the default branch is recorded red (#1509), flow3 treats its failures as one shared problem. Only the marked
fix ticket (`red.fix_ticket`) builds, repairs and merges as normal. Every other flow:

- is paused as base-red when its fast check fails on a failure main already has, before any fixer runs;
- does not merge main in (the fast check and ship leave the base alone);
- does not merge its own work, unless a person used `--while-red` for that decision (`merge_override`).

Every rule reads the sweep state through `mainsweep.current_red`, which never raises. A state that cannot be read
counts as green, as the merge hold does today.
"""

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from scripts.flow3.types import CheckRun, FlowStop


def _red(ctx: Any) -> Optional[Dict[str, Any]]:
    """The saved red of this repo, or None when main is not recorded red (or the state cannot be read)."""
    from scripts.flow3 import mainsweep  # local: mainsweep imports the flow modules
    try:
        return mainsweep.current_red(Path(ctx.repo_root), int(ctx.cfg.check_sweep_every))
    except Exception:  # noqa: BLE001 - an unreadable state acts as green
        return None


def _fix_number(red: Dict[str, Any]) -> int:
    try:
        return int(red.get("fix_ticket") or 0)
    except (TypeError, ValueError):
        return 0


def _is_fix(ctx: Any, red: Dict[str, Any]) -> bool:
    number = _fix_number(red)
    return number > 0 and number == int(ctx.issue)


def is_fix_ticket(ctx: Any) -> bool:
    """True when main is recorded red and this flow's issue is the ticket marked as fixing it."""
    red = _red(ctx)
    return red is not None and _is_fix(ctx, red)


def hold_sync(ctx: Any) -> bool:
    """True when main is recorded red and this flow is not the fix ticket: main is not merged in."""
    red = _red(ctx)
    return red is not None and not _is_fix(ctx, red)


def frozen_line(ctx: Any) -> str:
    """The line that says main is frozen and which ticket fixes it (or that none is marked); "" when main is not red."""
    from scripts.flow3 import mainsweep
    red = _red(ctx)
    return mainsweep.fix_line(red) if red is not None else ""


def merge_block(ctx: Any) -> Optional[str]:
    """
    The refusal for a merge while main is red: the hold sentence and the fix line. None when main is not red, when
    this is the fix ticket, or when a person chose `--while-red` for this merge (flow data `merge_override.while_red`).
    The choice holds only for the red it was made on (`merge_override.tip`).
    """
    from scripts.flow3 import mainsweep
    red = _red(ctx)
    if red is None or _is_fix(ctx, red):
        return None
    override = ctx.flow.data("merge_override") or {}
    if override.get("while_red") is True and override.get("tip") == red.get("tip"):
        return None
    hold = mainsweep.merge_hold({"red": red}, int(ctx.cfg.check_sweep_every)) or "The default branch is red."
    return "%s %s" % (hold, mainsweep.fix_line(red))


def _unique(items: List[str]) -> List[str]:
    out: List[str] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def _sort(named: Any, red: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """
    The run's failures split into (on main, other). A test name is on main when main's red holds that name. Where a
    file's names are missing on either side, the file itself decides: on main when main's red names that file.
    """
    from scripts.flow3.failing_files import test_key
    red_names: Dict[str, Any] = red.get("names") or {}
    main_tests = {test_key(str(t)) for values in red_names.values() if isinstance(values, list) for t in values}
    red_files = {str(f) for f in red.get("files") or []}
    on_main: List[str] = []
    other: List[str] = []
    for f in named.files:
        run_tests = [str(t) for t in named.names.get(f) or []]
        main_side = red_names.get(f) or []
        if run_tests and main_side:
            on_main += [t for t in run_tests if test_key(t) in main_tests]
            other += [t for t in run_tests if test_key(t) not in main_tests]
        elif f in red_files:
            on_main.append(f)
        else:
            other.append(f)
    return _unique(on_main), _unique(other)


def pause_if_affected(ctx: Any, run: CheckRun, tried: List[str]) -> None:
    """
    While main is red, and this is not the fix ticket: when the red fast check `run` fails on a failure recorded on
    main, raise FlowStop('base-red') before any fixer runs. The evidence is the run's output. With no match, or when
    nothing can be named, return and the flow keeps working.
    """
    from scripts.flow3 import failing_files, mainsweep
    red = _red(ctx)
    if red is None or _is_fix(ctx, red):
        return
    try:
        named = failing_files.name_files(failing_files._text(run), failing_files._truncated(run), ctx.worktree, ctx.cfg)
    except Exception:  # noqa: BLE001 - nothing named, so nothing is judged on main
        return
    on_main, other = _sort(named, red)
    if not on_main:
        return
    plural = "s" if len(on_main) > 1 else ""
    if run.mode == "tests":
        subject = "the ticket's tests fail on main's own failure%s" % plural
    else:
        subject = "the %s check fails on main's own failure%s" % ("full" if run.mode == "full" else "fast", plural)
    parts = ["%s: %s" % (subject, ", ".join(on_main))]
    if other:
        parts.append("other failures, not on main: %s" % ", ".join(other))
    reason = "%s. %s A resume after main is green merges main in and goes on." % (
        "; ".join(parts), mainsweep.fix_line(red))
    raise FlowStop("base-red", reason, evidence=run.output_path or None,
                   tried=list(tried) + ["paused before any fixer round"])
