"""
Is a question low stakes enough for the driver to settle with its recommended option, with no card? (#1118)

The rule (`questions.stakes: low` in flow.yaml, the default; `off` turns it off): every finding the question is
about is low or nit severity (finding_route.LOW_SEVERITIES), names a file this ticket changes, and is not critical
or security-flagged (a security lens, flag or category), and the question is not a `risk` or `purpose` question. A
question with no finding behind it is never low stakes.

`low_stakes` returns the reason, or None. The review step sets it on the question as `low_stakes`, and
questions._decide answers such a question with the recommended option, source `driver`, reason
"low stakes: <reason>". The answer is recorded like any other and listed at the merge gate, where the human can
overrule it.
"""
from typing import Any, Iterable, Mapping, Optional, Sequence

from scripts.flow3 import finding_route

__all__ = ["NEVER_LOW", "is_security", "low_stakes"]

# Question kinds the driver never settles on stakes.
NEVER_LOW = ("risk", "purpose")


def _norm(path: str) -> str:
    p = str(path or "").strip()
    while p.startswith("./"):
        p = p[2:]
    return p


def is_security(f: Mapping[str, Any]) -> bool:
    """
    Security-flagged: the lens names security (case-insensitive), the `security` flag is truthy, or the `category`
    is `security`. The one predicate every flow3 step uses for "is this a security finding" (#1117).
    """
    return ("security" in str(f.get("lens") or "").lower() or bool(f.get("security"))
            or str(f.get("category") or "").strip().lower() == "security")


def low_stakes(item: Mapping[str, Any], ctx: Any, changed: Optional[Iterable[str]] = None) -> Optional[str]:
    """
    The reason `item` is low stakes, or None. `item` is a question with its findings under `findings` (a list of
    finding dicts). `changed` is the files this ticket changes; `ctx.cfg.questions_stakes` must be `low`.
    """
    if str(getattr(getattr(ctx, "cfg", None), "questions_stakes", "low")) != "low":
        return None
    if str(item.get("kind") or "") in NEVER_LOW:
        return None
    findings: Sequence[Mapping[str, Any]] = [f for f in item.get("findings") or [] if isinstance(f, Mapping)]
    if not findings:
        return None
    own = {_norm(c) for c in changed or [] if _norm(c)}
    files = []
    for f in findings:
        sev = str(f.get("severity") or "").strip().lower()
        if sev == "critical" or not finding_route.is_low(sev) or is_security(f):
            return None
        path = _norm(str(f.get("file") or ""))
        if not path or path not in own:
            return None
        files.append(path)
    sevs = sorted({str(f.get("severity") or "").strip().lower() for f in findings})
    return "%s severity, in %s, which this ticket changes" % ("/".join(sevs), ", ".join(dict.fromkeys(files)))
