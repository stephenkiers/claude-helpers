"""
Is a question low stakes enough for the driver to settle with its recommended option, with no card? (#1118, #1117)

Two things must hold. Eligibility (`low_stakes`; `questions.stakes: low` in flow.yaml, the default, `off` turns it
off): every finding the question is about is low or nit severity (finding_route.LOW_SEVERITIES), names a file this
ticket changes, and is not security-flagged (a security lens, flag or category), and the question is not a `risk` or
`purpose` question. A question with no finding behind it is never low stakes. And a cited basis the driver has
checked (`verify_basis`, #1117): a human's earlier answer, a project or personal rule, or a pattern already in the
code at the merge base. Severity alone settles nothing: an eligible question with no verified basis is asked.

The review step sets both on the question (`low_stakes`, the eligibility reason, and `basis_verified`, the basis
lines), and questions._decide answers such a question with the recommended option, source `driver`, `settled:
low_stakes`, its reason the basis lines. The answer is recorded like any other and listed at the merge gate with
its basis, where the human can overrule it.
"""
import posixpath
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Optional, Sequence

from scripts.flow3 import finding_route

if TYPE_CHECKING:
    from scripts.flow3.repoconfig import RepoConfig
    from scripts.flow3.context import Ctx
    from scripts.flow3.principles import Principle

__all__ = ["NEVER_LOW", "enabled", "is_security", "low_stakes", "verify_basis"]

# Question kinds the driver never settles on stakes, and never by reusing an earlier answer.
NEVER_LOW = ("risk", "purpose")
# A code-pattern quote longer than this is not checked: the basis is a pattern, not a file.
MAX_QUOTE_LINES = 20
_QUOTE_SHOWN = 160


def _norm(path: str) -> str:
    p = str(path or "").strip()
    while p.startswith("./"):
        p = p[2:]
    return p


def enabled(cfg: "RepoConfig") -> bool:
    """True when the repo lets the driver settle low-stakes questions (`questions.stakes: low`)."""
    return cfg.questions_stakes == "low"


def is_security(f: Mapping[str, Any]) -> bool:
    """
    Security-flagged: the lens names security (case-insensitive), the `security` flag is truthy, or the `category`
    is `security`. The one predicate every flow3 step uses for "is this a security finding" (#1117).
    """
    return ("security" in str(f.get("lens") or "").lower() or bool(f.get("security"))
            or str(f.get("category") or "").strip().lower() == "security")


def low_stakes(item: Mapping[str, Any], ctx: "Ctx", changed: Optional[Iterable[str]] = None) -> Optional[str]:
    """
    The reason `item` is eligible to be settled on stakes, or None. `item` is a question with its findings under
    `findings` (a list of finding dicts). `changed` is the files this ticket changes; the repo must have
    `questions.stakes: low` (enabled). Eligibility alone settles nothing: see verify_basis.
    """
    if not enabled(ctx.cfg):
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
        if not finding_route.is_low(sev) or is_security(f):
            return None
        path = _norm(str(f.get("file") or ""))
        if not path or path not in own:
            return None
        files.append(path)
    sevs = sorted({str(f.get("severity") or "").strip().lower() for f in findings})
    return "%s severity, in %s, which this ticket changes" % ("/".join(sevs), ", ".join(dict.fromkeys(files)))


def _shown(text: str) -> str:
    one = " ".join(str(text or "").split())
    return one if len(one) <= _QUOTE_SHOWN else one[:_QUOTE_SHOWN - 3] + "..."


def _human_answer(ctx: "Ctx", ref: str) -> Optional[str]:
    """`your answer to <ref>: "<answer>"` when `ref` names an answer the human gave (this flow's question id, or
    `decision:<flow>/<question id>` in the repo's decision log, not superseded), else None."""
    from scripts.flow3 import flow_rulings, principles
    if ref.startswith("decision:"):
        flow_name, _, qid = ref[len("decision:"):].rpartition("/")
        if not flow_name or not qid:
            return None
        rows = principles.read_decisions(ctx.repo)
        replaced = principles.superseded(rows)
        mine = [r for r in rows if r.get("flow") == flow_name and r.get("id") == qid
                and (r.get("overruled") or (flow_name, qid) not in replaced)]
        if not mine or mine[-1].get("source") != "human":
            return None
        return 'your answer to %s/%s: "%s"' % (flow_name, qid, _shown(str(mine[-1].get("answer_text")
                                                                         or mine[-1].get("answer") or "")))
    try:
        rulings = flow_rulings.rulings_of(ctx.flow)
    except (OSError, ValueError):
        return None
    row = next((r for r in reversed(rulings) if r.get("id") == ref), None)
    if row is None:
        return None
    return 'your answer to %s: "%s"' % (ref, _shown(str(row.get("answer_text") or row.get("answer") or "")))


def _project_rule(ctx: "Ctx", ref: str, rules: Optional[Sequence["Principle"]]) -> Optional[str]:
    """`project rule <id>: "<statement>"` when `ref` is a project or personal principle (never a seed one)."""
    from scripts.flow3 import principles
    if rules is None:
        try:
            rules = principles.load_for(ctx)[1]
        except (OSError, ValueError):
            return None
    rule = next((p for p in rules if p.id == ref), None)
    if rule is None or rule.scope not in (principles.PROJECT_SCOPE, principles.PERSONAL_SCOPE):
        return None
    return 'project rule %s: "%s"' % (rule.id, _shown(rule.statement))


def _safe_path(raw: str) -> Optional[str]:
    """The repo-relative path of a `path[:line]` citation, or None when it is absolute, leaves the worktree or is
    under .git."""
    path = str(raw or "").strip()
    head, sep, tail = path.rpartition(":")
    if sep and tail.isdigit():
        path = head
    path = _norm(path)
    if not path or path.startswith("/") or "\\" in path:
        return None
    parts = posixpath.normpath(path).split("/")
    if ".." in parts or ".git" in parts or parts[0] in ("", "."):
        return None
    return "/".join(parts)


def _code_pattern(ctx: "Ctx", files: Any, quote: str) -> Optional[str]:
    """`the existing pattern in <file>: "<first line>"` when every non-blank line of `quote` (1 to MAX_QUOTE_LINES
    of them, whitespace around each stripped) is a line of one cited file as it was at the merge base, so the pattern
    pre-dates this ticket. No merge base, a bad path, a missing file or no match: None."""
    from scripts.flow3 import gitops, north_star
    want = [ln.strip() for ln in str(quote or "").splitlines() if ln.strip()]
    if not want or len(want) > MAX_QUOTE_LINES or not isinstance(files, list) or not files:
        return None
    paths = [_safe_path(str(f)) for f in files]
    if any(p is None for p in paths):
        return None
    try:
        base = north_star.merge_base(ctx)
    except (gitops.GitError, OSError, RuntimeError):  # RuntimeError: no worktree yet
        return None
    if not base:
        return None
    for raw, path in zip(files, paths):
        try:
            text = gitops.git(["show", "%s:%s" % (base, path)], ctx.worktree)
        except (gitops.GitError, OSError, RuntimeError):
            continue
        have = {ln.strip() for ln in text.splitlines()}
        if all(w in have for w in want):
            return 'the existing pattern in %s: "%s"' % (str(raw).strip(), _shown(want[0]))
    return None


def verify_basis(basis: Any, ctx: "Ctx", rules: Optional[Sequence["Principle"]] = None) -> Optional[str]:
    """
    The readable line for a cited basis the driver has checked, or None when it does not check out (#1117):
    - `{"type": "human_answer", "ref": "<question id>" | "decision:<flow>/<question id>"}`: an answer the human gave
      (never one the driver, a principle, a scout, the panel, an epic ruling or a reuse gave).
    - `{"type": "project_rule", "ref": "<principle id>"}`: a project or personal principle (`rules`, else
      principles.load_for), never a seed one.
    - `{"type": "code_pattern", "files": ["path[:line]", ...], "quote": "..."}`: see _code_pattern.
    """
    if not isinstance(basis, Mapping):
        return None
    kind = str(basis.get("type") or "")
    ref = str(basis.get("ref") or "").strip()
    if kind == "human_answer" and ref:
        return _human_answer(ctx, ref)
    if kind == "project_rule" and ref:
        return _project_rule(ctx, ref, rules)
    if kind == "code_pattern":
        return _code_pattern(ctx, basis.get("files"), str(basis.get("quote") or ""))
    return None

