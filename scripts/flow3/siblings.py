"""
The sibling set (#679, PROGRESS.md decision 70): the tickets a plan question's options may name in `affects`.

The driver reads its sources once per flow, on the first plan entry, and saves them in flow data under
`questions.SIBLINGS_KEY`: the ticket's registry links (the tickets it requires, the tickets that require it, and
related tickets either way), the other tickets of its epic group (`epic_rulings.group_of`, never a flow3 fleet),
the tickets it depends on (`depends_on`), and the repository's open issues and pull requests
(`Provider.list_open`). When a ticket has several relations the first of requires, required_by, related and
epic wins. A resumed plan never reads them again, and
the prompt block and the card filter both come from that one saved value. A failed read is recorded as
`degraded` and journaled, never a stop. The ticket itself is never in the set.
"""

import secrets
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Final, List, Mapping, Optional, Sequence, Tuple, TypedDict

from scripts.flow3 import epic_rulings, questions, record, tickets as registry
from scripts.flow3.context import Ctx

# Open issues, and open pull requests, read per kind.
OPEN_LIMIT: Final = 100
# The most entry lines the plan prompt shows.
BLOCK_MAX: Final = 60
UNLOADED_TITLE: Final = "(closed or not loaded)"
# The longest degraded reason the prompt shows; reasons quote gh output, which is untrusted.
REASON_MAX: Final = 160

# "depends_on" is the `depends_on` argument (the issue's own list); "fleet" is kept for sets saved before #786.
_ORDER = {"requires": 0, "depends_on": 0, "required_by": 1, "related": 2, "epic": 3, "fleet": 3, "issue": 4,
          "pr": 5}
_LABEL = {"requires": "this ticket depends on it", "depends_on": "this ticket depends on it",
          "required_by": "depends on this ticket", "related": "related ticket", "epic": "same epic",
          "fleet": "same fleet", "issue": "open issue", "pr": "open pull request"}


def _registry_links(repo: str, me: int) -> List[Tuple[int, str]]:
    """(issue, relation) from the ticket registry: requires, required_by, related (either way), in that order."""
    rows = [r for r in registry.load(repo) if r.get("state") != "removed"]
    mine = next((r for r in rows if r.get("issue") == me), None)
    out: List[Tuple[int, str]] = []
    if mine is not None:
        out += [(n, "requires") for n in registry._requires_of(mine)]
    epics = {r["issue"] for r in rows if r.get("kind") == "epic"}
    out += [(n, "required_by") for n in registry.required_by(rows).get(me, []) if n not in epics]
    related = list(mine.get("related") or []) if mine is not None else []
    related += [r["issue"] for r in rows if me in (r.get("related") or [])]
    out += [(n, "related") for n in related]
    return out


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

    linked: List[Tuple[int, str]] = []
    try:
        linked = _registry_links(ctx.repo, me)
    except Exception as exc:  # noqa: BLE001 - any registry failure means no links, never a stop (D10)
        degraded.append("ticket links: %s" % exc)
        record.journal(ctx.flow, "Sibling set: could not read the ticket links (%s); treated as none." % exc)
    linked += [(int(raw), "depends_on") for raw in depends_on]
    try:
        doc = epic_rulings.group_of(ctx.repo, me)
        members = doc.get("tickets") if isinstance(doc, dict) else None
        if isinstance(members, list):
            linked += [(int(t.get("issue") or 0), "epic") for t in members if isinstance(t, dict)]
    except Exception as exc:  # noqa: BLE001 - any epic failure means no epic, never a stop (D10)
        degraded.append("epic: %s" % exc)
        record.journal(ctx.flow, "Sibling set: could not read the epic group (%s); treated as no epic." % exc)
    for n, relation in linked:
        if isinstance(n, int) and not isinstance(n, bool) and n > 0 and n != me:
            if n not in found or _ORDER[relation] < _ORDER[found[n]["relation"]]:
                found[n] = SiblingEntry(title="", relation=relation)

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
        return ("(No sibling tickets: this ticket is in no epic, is linked to no ticket, and no other issue or "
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
