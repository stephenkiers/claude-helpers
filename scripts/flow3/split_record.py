"""Local split records: a parent ticket split into children, stored under tickets.repo_dir(repo)/splits/."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, TypedDict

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


def read(repo: str, parent: int) -> Optional[SplitRecord]:
    path = _path(repo, parent)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    children_raw = data.get("children")
    if not isinstance(children_raw, list):
        children_raw = []
    children: List[SplitChild] = []
    for row in children_raw:
        child = _clean_child(row)
        if child is not None:
            children.append(child)
    rec = dict(data)
    rec["children"] = children
    return rec  # type: ignore[return-value]


def parent_of(repo: str, issue: int) -> Optional[SplitRecord]:
    directory = _dir(repo)
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob("*.json")):
        try:
            parent = int(path.stem)
        except ValueError:
            continue
        rec = read(repo, parent)
        if rec is None:
            continue
        if any(child["number"] == issue for child in rec["children"]):
            return rec
    return None
