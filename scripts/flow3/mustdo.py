"""
The must-do list (#1176): what this ticket must not ship without, kept in flow data `mustdo`.

An item is {id, source, text, severity, status, reason, disposition, issue}:
  - source `answer`: a review finding the human answered `fix` on (the finding's own id);
  - source `sendback`: one point of a send-back note from the merge gate (`sb<N>-<i>`, N the send-back batch);
  - source `cap`: a critical or high finding of the last review round still not fixed when the review cap
    was reached (the finding's own id).
`status` is `open`, `fixed` (only when the fix verifier said so) or `dispositioned` (the human decided at the
pre-ship gate: `followup` with an issue, `left` with a reason, or `hand`, finished by hand).

Items are added as they arise and never removed; a repeat add of an id is ignored. This module makes no model
calls; the fix stage (steps/fix.py) verifies items and runs the gate, and the merge gate shows the list.
"""

import re
from typing import Any, Dict, Iterable, List, Optional

KEY = "mustdo"
SOURCES = ("answer", "sendback", "cap")
STATUSES = ("open", "fixed", "dispositioned")
DISPOSITIONS = ("followup", "left", "hand", "first")
CAP_SEVERITIES = ("critical", "high")

Doc = Dict[str, Any]

_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9`\"'(])")
_SB_ID = re.compile(r"^sb(\d+)-\d+$")


def _d(value: Any) -> Doc:
    return value if isinstance(value, dict) else {}


def items(flow: Any) -> List[Doc]:
    """Every must-do item, in the order they were added."""
    return [dict(i) for i in _d(flow.data(KEY)).get("items") or [] if isinstance(i, dict) and i.get("id")]


def _save(flow: Any, rows: List[Doc]) -> None:
    flow.set_data(KEY, {"items": rows})


def open_items(flow: Any) -> List[Doc]:
    return [i for i in items(flow) if i.get("status") == "open"]


def add(flow: Any, new: Iterable[Doc]) -> List[str]:
    """Add items not already on the list (by id), each open. Returns the ids added."""
    rows = items(flow)
    known = {str(i["id"]) for i in rows}
    added: List[str] = []
    for item in new:
        iid = str(item.get("id") or "")
        if not iid or iid in known:
            continue
        known.add(iid)
        added.append(iid)
        rows.append({"id": iid, "source": str(item.get("source") or ""), "text": str(item.get("text") or ""),
                     "severity": str(item.get("severity") or ""), "status": "open", "reason": "",
                     "disposition": "", "issue": None})
    if added:
        _save(flow, rows)
    return added


def split_sendback(notes: str) -> List[str]:
    """
    A send-back note as separate points, deterministically: bullet or numbered lines are one point each (an
    unmarked line after a bullet continues it); otherwise each non-empty line is a point; a single line is split
    into sentences. Empty notes give [].
    """
    lines = [ln.rstrip() for ln in str(notes or "").splitlines() if ln.strip()]
    if not lines:
        return []
    if any(_BULLET.match(ln) for ln in lines):
        points: List[str] = []
        for ln in lines:
            if _BULLET.match(ln) or not points:
                points.append(_BULLET.sub("", ln).strip())
            else:
                points[-1] += " " + ln.strip()
        return [p for p in points if p]
    if len(lines) > 1:
        return [ln.strip() for ln in lines]
    return [s.strip() for s in _SENTENCE_END.split(lines[0].strip()) if s.strip()]


def _batches(rows: List[Doc]) -> int:
    nums = [int(m.group(1)) for m in (_SB_ID.match(str(i.get("id"))) for i in rows) if m]
    return max(nums) if nums else 0


def add_sendback(flow: Any, notes: str) -> List[str]:
    """Split a send-back note into items `sb<N>-<i>` (N: one more than the last batch). Returns their ids."""
    points = split_sendback(notes)
    n = _batches(items(flow)) + 1
    return add(flow, [{"id": "sb%d-%d" % (n, k), "source": "sendback", "text": text}
                      for k, text in enumerate(points, 1)])


def record_sendback(flow: Any, notes: str) -> List[str]:
    """
    A send-back note (from the merge gate, or a retry note at the pre-ship gate): its items, and data.sendback,
    unhandled until every item is closed. An earlier send-back still unhandled keeps its items in the record.
    Returns the ids this note added.
    """
    new = add_sendback(flow, notes)
    ids = list(new)
    sb = _d(flow.data("sendback"))
    if sb and not sb.get("handled"):
        notes = "\n".join(x for x in (str(sb.get("notes") or "").strip(), notes.strip()) if x)
        ids = [str(i) for i in sb.get("items") or []] + ids
    flow.set_data("sendback", {"notes": notes, "handled": not ids, "items": ids})
    return new


def ensure_sendback(flow: Any) -> List[str]:
    """
    The open send-back items. An unhandled send-back recorded without items (written before the must-do list,
    or by hand) is split into items first.
    """
    sb = _d(flow.data("sendback"))
    notes = str(sb.get("notes") or "").strip()
    if notes and not sb.get("handled") and not sb.get("items"):
        flow.set_data("sendback", {**sb, "items": add_sendback(flow, notes)})
    return [str(i["id"]) for i in open_items(flow) if i.get("source") == "sendback"]


def _settle_sendback(flow: Any) -> None:
    """Mark data.sendback handled once every one of its items is fixed or dispositioned."""
    sb = _d(flow.data("sendback"))
    ids = [str(i) for i in sb.get("items") or []]
    if not sb or sb.get("handled") or not ids:
        return
    status = {str(i["id"]): i.get("status") for i in items(flow)}
    if all(status.get(i, "open") != "open" for i in ids):
        flow.set_data("sendback", {**sb, "handled": True})


def _findings(flow: Any) -> Dict[str, Doc]:
    return {str(f.get("id")): f for r in flow.data("review").get("rounds") or [] if isinstance(r, dict)
            for f in r.get("findings") or [] if isinstance(f, dict)}


def sync_answers(flow: Any) -> List[str]:
    """Add every finding the human answered `fix` on, in any review round. Returns the ids added."""
    found = _findings(flow)
    new: List[Doc] = []
    for rnd in flow.data("review").get("rounds") or []:
        for fid, a in _d(_d(rnd).get("answers")).items():
            a = _d(a)
            if a.get("source") == "human" and a.get("option_id") == "fix":
                f = found.get(str(fid), {})
                new.append({"id": str(fid), "source": "answer", "text": str(f.get("title") or fid),
                            "severity": str(f.get("severity") or "")})
    return add(flow, new)


def fixed_finding_ids(flow: Any) -> List[str]:
    return [str(i) for r in flow.data("fix").get("rounds") or [] if isinstance(r, dict) for i in r.get("fixed") or []]


def add_cap(flow: Any) -> List[str]:
    """
    At the review cap: every critical or high `doing_it` finding of the last review round that no fix round
    fixed. Returns the ids added.
    """
    rounds = [r for r in flow.data("review").get("rounds") or [] if isinstance(r, dict)]
    if not rounds:
        return []
    done = set(fixed_finding_ids(flow))
    new = [{"id": str(f.get("id")), "source": "cap", "text": str(f.get("title") or f.get("id")),
            "severity": str(f.get("severity") or "")}
           for f in rounds[-1].get("findings") or [] if isinstance(f, dict)
           and f.get("bucket") == "doing_it" and str(f.get("severity") or "").lower() in CAP_SEVERITIES
           and str(f.get("id")) not in done]
    return add(flow, new)


def mark_fixed(flow: Any, ids: Iterable[str]) -> None:
    """Mark open items fixed (the verifier said so), then settle the send-back."""
    wanted = {str(i) for i in ids}
    rows = items(flow)
    changed = False
    for row in rows:
        if row["id"] in wanted and row.get("status") == "open":
            row["status"] = "fixed"
            changed = True
    if changed:
        _save(flow, rows)
    _settle_sendback(flow)


def dispose(flow: Any, ids: Iterable[str], disposition: str, reason: str, issue: Optional[int] = None,
            unfiled: bool = False) -> None:
    """Record the human's disposition on open items, then settle the send-back. `unfiled` marks a follow-up that is
    on the sign-off list and has no issue yet (#1290)."""
    if disposition not in DISPOSITIONS:
        raise ValueError("unknown disposition %r" % disposition)
    wanted = {str(i) for i in ids}
    rows = items(flow)
    for row in rows:
        if row["id"] in wanted and row.get("status") == "open":
            row.update({"status": "dispositioned", "disposition": disposition, "reason": reason, "issue": issue})
            if unfiled:
                row["unfiled"] = True
    _save(flow, rows)
    _settle_sendback(flow)


def redispose(flow: Any, ids: Iterable[str], disposition: str, reason: str, issue: Optional[int] = None) -> None:
    """Bring items recorded as a follow-up up to date once the person has answered the sign-off list (#1290)."""
    if disposition not in DISPOSITIONS:
        raise ValueError("unknown disposition %r" % disposition)
    wanted = {str(i) for i in ids}
    rows = items(flow)
    for row in rows:
        if row["id"] in wanted and row.get("disposition") == "followup" and not row.get("issue"):
            row.update({"disposition": disposition, "reason": reason, "issue": issue})
    _save(flow, rows)


_SOURCE_WORDS = {"answer": "you asked for this fix", "sendback": "your send-back note",
                 "cap": "a serious finding left when the review rounds ran out"}
_DISPOSITION_WORDS = {"followup": "filed as a follow-up", "left": "left as-is", "hand": "finished by hand",
                      "first": "landed first in"}


def plain(item: Doc) -> str:
    """An item in words for a question card: its text and where it came from."""
    return "%s (%s)" % (" ".join(str(item.get("text") or "").split()),
                        _SOURCE_WORDS.get(str(item.get("source")), str(item.get("source") or "")))


def state_text(item: Doc) -> str:
    """Where an item stands, in words: `open`, `fixed`, or the disposition with its issue and reason."""
    status = str(item.get("status") or "open")
    if status != "dispositioned":
        return status
    how = _DISPOSITION_WORDS.get(str(item.get("disposition")), str(item.get("disposition") or ""))
    if item.get("disposition") == "followup" and not item.get("issue") and item.get("unfiled"):
        how = "to be filed as a follow-up"
    if item.get("issue"):
        how += " #%s" % item["issue"]
    if item.get("reason"):
        how += " (%s)" % " ".join(str(item["reason"]).split())
    return how


def describe(item: Doc) -> str:
    """One plain line for an item: where it stands, what it is, and where it came from."""
    where = _SOURCE_WORDS.get(str(item.get("source")), str(item.get("source") or ""))
    return "%s: %s [%s, %s]" % (state_text(item).upper() if item.get("status") != "dispositioned"
                                else state_text(item), " ".join(str(item.get("text") or "").split()),
                                where, item.get("id"))


def lines(flow: Any) -> List[str]:
    """The merge gate's lines: one per item, open ones first."""
    rows = items(flow)
    order = {"open": 0, "dispositioned": 1, "fixed": 2}
    return ["  - " + describe(i) for i in sorted(rows, key=lambda i: order.get(str(i.get("status")), 0))]
