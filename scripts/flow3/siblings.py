"""
The sibling set (#679, PROGRESS.md decision 70): the tickets a plan question's options may name in `affects`.

The driver reads three sources once per flow, on the first plan entry, and saves them in flow data under
`questions.SIBLINGS_KEY`: the ticket's fleet (`epic_rulings.fleet_of`), the tickets it depends on, and the
repository's open issues and pull requests (`Provider.list_open`). A resumed plan never reads them again, and
the prompt block and the card filter both come from that one saved value. A failed read is recorded as
`degraded` and journaled, never a stop. The ticket itself is never in the set.
"""

import secrets
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Final, List, Mapping, Optional, Sequence, Tuple, TypedDict

from scripts.flow3 import epic_rulings, questions, record
from scripts.flow3.context import Ctx

# Open issues, and open pull requests, read per kind.
OPEN_LIMIT: Final = 100
# The most entry lines the plan prompt shows.
BLOCK_MAX: Final = 60
UNLOADED_TITLE: Final = "(closed or not loaded)"
# The longest degraded reason the prompt shows; reasons quote gh output, which is untrusted.
REASON_MAX: Final = 160

_ORDER = {"fleet": 0, "depends_on": 1, "issue": 2, "pr": 3}
_LABEL = {"fleet": "same fleet", "depends_on": "this ticket depends on it", "issue": "open issue",
          "pr": "open pull request"}


class SiblingEntry(TypedDict):
    title: str
    relation: str


class SiblingSet(TypedDict):
    issues: Dict[str, SiblingEntry]
    read_at: str
    degraded: List[str]


def build(ctx: Ctx, depends_on: Sequence[int]) -> SiblingSet:
    """Read the three sources. Does not save. Never raises for a failed read."""
    me = ctx.issue
    found: Dict[int, SiblingEntry] = {}
    degraded: List[str] = []

    fleet_entries: Dict[int, SiblingEntry] = {}
    try:
        doc = epic_rulings.fleet_of(ctx.repo, me)
        tickets = doc.get("tickets") if isinstance(doc, dict) else None
        if isinstance(tickets, list):
            for t in tickets:
                if not isinstance(t, dict):
                    continue
                n = int(t.get("issue") or 0)
                if n > 0 and n != me:
                    fleet_entries[n] = SiblingEntry(title="", relation="fleet")
    except Exception as exc:  # noqa: BLE001 - any fleet failure means no fleet, never a stop (D10)
        fleet_entries = {}
        degraded.append("fleet: %s" % exc)
        record.journal(ctx.flow, "Sibling set: could not read the fleet (%s); treated as no fleet." % exc)
    found.update(fleet_entries)

    for raw in depends_on:
        n = int(raw)
        if n > 0 and n != me and n not in found:
            found[n] = SiblingEntry(title="", relation="depends_on")

    try:
        items = list(ctx.provider.list_open(OPEN_LIMIT))
    except Exception as exc:  # noqa: BLE001 - the open list is best effort, never a stop (D3)
        items = []
        reason = str(exc) or type(exc).__name__
        degraded.append("open issues and pull requests: %s" % reason)
        record.journal(ctx.flow, "Sibling set: could not list open issues and pull requests (%s); the plan "
                                 "prompt says so." % reason)
    for item in items:
        if item.number <= 0 or item.number == me:
            continue
        if item.number in found:
            found[item.number]["title"] = item.title
        else:
            found[item.number] = SiblingEntry(title=item.title, relation=item.kind)

    for entry in found.values():
        if not entry["title"]:
            entry["title"] = UNLOADED_TITLE

    return SiblingSet(issues={str(n): e for n, e in found.items()},
                      read_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      degraded=degraded)


def ensure(ctx: Ctx, depends_on: Sequence[int]) -> Dict[str, Any]:
    """The saved sibling set; read and saved on the first call of a flow only."""
    saved = ctx.flow.data(questions.SIBLINGS_KEY)
    if saved.get("read_at"):
        return saved
    built: Dict[str, Any] = dict(build(ctx, depends_on))
    ctx.flow.set_data(questions.SIBLINGS_KEY, built)
    return built


def _entries(sset: Mapping[str, Any]) -> List[Tuple[int, str, str]]:
    issues = sset.get("issues")
    out: List[Tuple[int, str, str]] = []
    if not isinstance(issues, dict):
        return out
    for k, v in issues.items():
        if isinstance(k, bool):
            continue
        try:
            n = int(str(k))
        except ValueError:
            continue
        if not isinstance(v, dict):
            continue
        out.append((n, str(v.get("relation") or ""), str(v.get("title") or "")))
    out.sort(key=lambda e: (_ORDER.get(e[1], 9), e[0]))
    return out


def render_block(sset: Mapping[str, Any], token: Optional[Callable[[], str]] = None) -> Tuple[str, str]:
    """The prompt block and its fence tag. Titles are data; the tag never appears in any title."""
    draw = token or (lambda: secrets.token_hex(8))
    entries = _entries(sset)
    titles = [t for _, _, t in entries]
    tag = draw()
    while any(("s-" + tag) in t for t in titles):
        tag = draw()
    degraded = [" ".join(str(r).split())[:REASON_MAX] for r in sset.get("degraded") or []]
    if not entries:
        if degraded:
            return ("(No sibling tickets could be read: %s. Leave `affects` out.)" % "; ".join(degraded), tag)
        return ("(No sibling tickets: this ticket is in no fleet, depends on no ticket, and no other issue or "
                "pull request is open. Leave `affects` out.)", tag)
    lines = ["[s-%s] begin" % tag]
    for n, relation, title in entries[:BLOCK_MAX]:
        flat = " ".join(title.splitlines())
        lines.append("- #%d (%s) %s" % (n, _LABEL.get(relation, relation), flat))
    rest = len(entries) - BLOCK_MAX
    if rest > 0:
        lines.append("(%d more not shown)" % rest)
    lines.append("[s-%s] end" % tag)
    if degraded:
        lines.append("Not complete: %s." % "; ".join(degraded))
    return "\n".join(lines), tag
