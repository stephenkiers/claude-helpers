"""
Where a review finding goes: fixed in this PR, or filed as a follow-up issue (#981). Pure: no I/O, no git.

The rule. A finding is fixed in this PR only when at least one fix guard holds:

- it is a defect in the ticket's own change;
- it is within the ticket's own requirements (the ticket would not be done without it);
- it is high or critical severity, unless it is beyond the ticket (#1118: a major beyond-ticket finding is filed as
  its own follow-up issue, not fixed here);
- it is a related low: low severity, and its fix stays inside files this PR already changes without widening
  behaviour (so it can only hold when no file guard does).

Otherwise it is filed as a follow-up issue. Filing is the default, so a finding with no guard at all is filed.
Two file guards are named so the record can say why: the fix touches files this PR did not change, and the fix
widens behaviour beyond what the ticket asked for. When a fix guard and a file guard both hold, fixing in this
PR wins, and the route says it overrode a file guard.

The review step calls it through scripts/flow3/steps/review_route.py.
"""
from dataclasses import dataclass
from typing import Iterable, Optional, Tuple

__all__ = [
    "FIX", "FILE",
    "OWN_CHANGE", "REQUIRED", "SEVERITY", "RELATED_LOW", "OUTSIDE_FILES", "WIDENS",
    "FIX_GUARDS", "FILE_GUARDS", "HIGH_SEVERITIES", "LOW_SEVERITIES", "SEVERITY_RANK", "is_low", "is_high",
    "severity_rank",
    "Signals", "Route", "route", "norm_path", "outside_files", "reason_line",
]

FIX = "fix"
FILE = "file"

OWN_CHANGE = "own_change"
REQUIRED = "required"
SEVERITY = "severity"
RELATED_LOW = "related_low"
OUTSIDE_FILES = "outside_files"
WIDENS = "widens"

# Guard names, in the fixed order a Route lists them.
FIX_GUARDS: Tuple[str, ...] = (OWN_CHANGE, REQUIRED, SEVERITY, RELATED_LOW)
FILE_GUARDS: Tuple[str, ...] = (OUTSIDE_FILES, WIDENS)

# Severities that count as the severity guard (compared lower-cased and stripped).
HIGH_SEVERITIES = frozenset({"critical", "high", "urgent"})
# Severities that count as low for the related-low guard (compared the same way).
LOW_SEVERITIES = frozenset({"low", "nit", "minor"})

# One plain phrase per guard, for reason_line.
_PHRASES = {
    OWN_CHANGE: "a defect in the ticket's own change",
    REQUIRED: "within the ticket's own requirements",
    SEVERITY: "high severity",
    RELATED_LOW: "a low-severity fix inside files this PR already changes",
    OUTSIDE_FILES: "the fix touches files this PR did not change",
    WIDENS: "the fix widens behaviour beyond what the ticket asked for",
}
_NO_GUARD = "outside the ticket's own change and requirements"


@dataclass(frozen=True)
class Signals:
    """What is known about one finding. `severity` is as findings carry it; anything not high counts as not high."""
    severity: Optional[str]
    own_change: bool
    required: bool
    outside_files: bool
    widens: bool
    # The triage called it beyond the ticket: the severity guard does not hold for it (#1118).
    beyond: bool = False


@dataclass(frozen=True)
class Route:
    """The decision: `action` is FIX or FILE; the guards that held, in fixed order; `overrode` when a fix guard
    beat a file guard."""
    action: str
    fix_guards: Tuple[str, ...]
    file_guards: Tuple[str, ...]
    overrode: bool


def _is_high(severity: Optional[str]) -> bool:
    return str(severity or "").strip().lower() in HIGH_SEVERITIES


def is_high(severity: Optional[str]) -> bool:
    """True when the severity is one of HIGH_SEVERITIES (lower-cased and stripped)."""
    return _is_high(severity)


# Worst first, for comparing two findings' severities (questions._reuse_by_rule, #1117). Unknown is None.
SEVERITY_RANK = {"critical": 0, "urgent": 0, "high": 1, "medium": 2, "low": 3, "minor": 3, "nit": 4}


def severity_rank(severity: Optional[str]) -> Optional[int]:
    """The rank of a severity in SEVERITY_RANK (0 is worst), or None when it is not one of them."""
    return SEVERITY_RANK.get(str(severity or "").strip().lower())


def is_low(severity: Optional[str]) -> bool:
    """True when the severity is one of LOW_SEVERITIES (lower-cased and stripped)."""
    return str(severity or "").strip().lower() in LOW_SEVERITIES


def route(sig: Signals) -> Route:
    """Fix when any fix guard holds, otherwise file. The related-low guard never holds beside a file guard, so it
    never makes `overrode` true. The severity guard never holds for a finding beyond the ticket."""
    held = {
        OWN_CHANGE: sig.own_change,
        REQUIRED: sig.required,
        SEVERITY: _is_high(sig.severity) and not sig.beyond,
        RELATED_LOW: is_low(sig.severity) and not sig.outside_files and not sig.widens,
        OUTSIDE_FILES: sig.outside_files,
        WIDENS: sig.widens,
    }
    fix_guards = tuple(g for g in FIX_GUARDS if held[g])
    file_guards = tuple(g for g in FILE_GUARDS if held[g])
    action = FIX if fix_guards else FILE
    return Route(action=action, fix_guards=fix_guards, file_guards=file_guards,
                 overrode=action == FIX and bool(file_guards))


def norm_path(path: str) -> str:
    """A repo path compared the routing way: stripped, with any leading `./` removed."""
    p = path.strip()
    while p.startswith("./"):
        p = p[2:]
    return p


def outside_files(fix_files: Iterable[str], changed_files: Iterable[str]) -> bool:
    """True when a fix file is not among the files this PR changed. No fix files known gives False."""
    changed = {norm_path(c) for c in changed_files if c and c.strip()}
    for f in fix_files:
        if not f or not f.strip():
            continue
        if norm_path(f) not in changed:
            return True
    return False


def _phrases(guards: Tuple[str, ...]) -> str:
    return "; ".join(_PHRASES[g] for g in guards)


def reason_line(r: Route) -> str:
    """One plain sentence saying where the finding went and why."""
    if r.action == FIX:
        if r.overrode:
            return "fixed in this PR although %s: %s" % (" and ".join(_PHRASES[g] for g in r.file_guards),
                                                         _phrases(r.fix_guards))
        return "fixed in this PR: %s" % _phrases(r.fix_guards)
    return "filed as a follow-up: %s" % (_phrases(r.file_guards) if r.file_guards else _NO_GUARD)
