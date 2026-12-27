"""Local split records: a parent ticket split into children, stored under tickets.repo_dir(repo)/splits/."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, TypedDict, cast

from scripts.flow3 import tickets
from scripts.workflow.fsutil import atomic_write_text


class SplitChild(TypedDict):
    number: int
    title: str
    depends_on: Optional[List[int]]  # structured children: 'number, title, dependencies' from the ticket; None = unknown (legacy record)


class InheritedRuling(TypedDict):
    parent: int
    question_id: str
    stage: str
    kind: str
    question: str
    options: List[Dict[str, str]]
    option_id: str
    answer_text: str
    reason: str
    source: str  # 'human' | 'epic:<R>' | 'gap' | 'direction'


class SplitRecord(TypedDict):
    parent: int
    parent_flow: str
    group_id: str
    children: List[SplitChild]
    decided_text: Dict[str, str]
    rulings: List[InheritedRuling]
    directions: List[str]


def _dir(repo: str) -> Path:
    return tickets.repo_dir(repo) / "splits"


def _path(repo: str, parent: int) -> Path:
    return _dir(repo) / f"{parent}.json"


def write(repo: str, rec: SplitRecord) -> None:
    path = _path(repo, int(rec["parent"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(rec, indent=2, sort_keys=True) + "\n")


def _clean_child(row: Any) -> Optional[SplitChild]:
    if not isinstance(row, dict):
        return None
    number = row.get("number")
    title = row.get("title")
    if not isinstance(number, int) or isinstance(number, bool) or not isinstance(title, str):
        return None
    deps = row.get("depends_on")
    if isinstance(deps, list) and all(isinstance(d, int) and not isinstance(d, bool) for d in deps):
        depends_on: Optional[List[int]] = list(deps)
    else:
        depends_on = None
    return {"number": number, "title": title, "depends_on": depends_on}


def exists(repo: str, parent: int) -> bool:
    """True when the record file is there, whether or not it can be read (see `read`)."""
    return _path(repo, parent).is_file()


def read(repo: str, parent: int) -> Optional[SplitRecord]:
    """
    The record for `parent`, every field checked and defaulted, or None when the file is missing, unreadable, not a
    JSON object, or its `parent` is not an int equal to the file's number. Use `exists` to tell a missing file from
    an unreadable one.
    """
    path = _path(repo, parent)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    stored = data.get("parent")
    if not isinstance(stored, int) or isinstance(stored, bool) or stored != parent:
        return None
    children_raw = data.get("children")
    children: List[SplitChild] = []
    for row in children_raw if isinstance(children_raw, list) else []:
        child = _clean_child(row)
        if child is not None:
            children.append(child)
    rulings_raw = data.get("rulings")
    rulings: List[InheritedRuling] = (
        [cast(InheritedRuling, r) for r in rulings_raw if isinstance(r, dict)] if isinstance(rulings_raw, list) else []
    )
    directions_raw = data.get("directions")
    directions = [str(x) for x in directions_raw if x is not None] if isinstance(directions_raw, list) else []
    decided_raw = data.get("decided_text")
    decided = {str(k): str(v) for k, v in decided_raw.items()} if isinstance(decided_raw, dict) else {}
    return {
        "parent": parent, "parent_flow": str(data.get("parent_flow") or ""),
        "group_id": str(data.get("group_id") or ""), "children": children, "decided_text": decided,
        "rulings": rulings, "directions": directions,
    }


def all_records(repo: str) -> List[SplitRecord]:
    """Every readable record in the repo, in parent-number order (sorted by file name)."""
    directory = _dir(repo)
    if not directory.is_dir():
        return []
    out: List[SplitRecord] = []
    for path in sorted(directory.glob("*.json")):
        try:
            parent = int(path.stem)
        except ValueError:
            continue
        rec = read(repo, parent)
        if rec is not None:
            out.append(rec)
    return out


def parent_of(repo: str, issue: int) -> Optional[SplitRecord]:
    """The readable record that lists `issue` as a child, or None."""
    for rec in all_records(repo):
        if any(child["number"] == issue for child in rec["children"]):
            return rec
    return None
