"""Keep every repo's worktrees/ folder out of Spotlight with an empty .metadata_never_index file.

The one place that knows the marker name, the repos root and which folders get the marker (ADR-0010,
2026-12-26 amendment). install.sh runs `ensure` (backfill) and `check` (drift); /setup-repo runs
`ensure --parent` on the folder it just made.

Standard library only, with no imports from this package: it runs both as
`python3 -m scripts.workflow.spotlight` and as a plain file through the ~/.claude/scripts symlink.

Only the marker's presence is checked. Whether Spotlight honours it is not: network and synced volumes
may ignore it.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Optional, Sequence

MARKER_NAME = ".metadata_never_index"


def _preferences_root() -> str:
    """The first `repos_root:` value in ~/.claude/preferences.yaml, or "" when absent or unreadable.

    Follows the shell in commands/setup-repo.md step 2: keep the two in step.
    """
    try:
        text = (Path.home() / ".claude" / "preferences.yaml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    match = re.search(r"^repos_root:(.*)$", text, re.M)
    if match is None:
        return ""
    value = re.sub(r"\s+#.*$", "", match.group(1)).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def resolve_repos_root() -> Path:
    """CLAUDE_REPOS_ROOT, else `repos_root:` in preferences.yaml, else ~/Repositories."""
    root = os.environ.get("CLAUDE_REPOS_ROOT", "")
    if not root.strip():
        root = _preferences_root()
    if not root.strip():
        root = "~/Repositories"
    if root == "~" or root.startswith("~/"):
        return Path.home() / root[2:]
    return Path(root)


def worktree_parents(root: Path) -> list[Path]:
    """Every real <root>/<entry>/worktrees folder, sorted. A missing root gives an empty list.

    One level only, and never through a symlink, so a repo folder linked to a network share is not
    entered. Single-tree repos (a .git beside worktrees/) are included on purpose.
    Raises OSError when the root exists but cannot be listed.
    """
    try:
        entries = sorted(root.iterdir())
    except FileNotFoundError:
        return []
    return [entry / "worktrees" for entry in entries
            if _is_real_dir(entry) and _is_real_dir(entry / "worktrees")]


def _is_real_dir(path: Path) -> bool:
    return os.path.isdir(path) and not os.path.islink(path)


def has_marker(parent: Path) -> bool:
    """True when anything at all sits at the marker path, a hand-made file included."""
    return os.path.lexists(parent / MARKER_NAME)


def ensure_marker(parent: Path) -> bool:
    """Create the empty marker in parent. False when it was already there (left untouched).

    Raises OSError when the marker cannot be written.
    """
    if has_marker(parent):
        return False
    try:
        with open(parent / MARKER_NAME, "x"):
            pass
    except FileExistsError:
        return False
    return True


def _ensure(parents: Sequence[Path]) -> int:
    """Mark every parent, carrying on past a failed write. 1 if any write failed."""
    code = 0
    for parent in parents:
        marker = parent / MARKER_NAME
        try:
            if ensure_marker(parent):
                print(f"Wrote {marker}")
        except OSError as exc:
            print(f"error: could not write {marker}: {exc.strerror or exc}", file=sys.stderr)
            code = 1
    return code


def _check(parents: Sequence[Path]) -> int:
    """Read-only: print each parent without the marker. 1 if any."""
    missing = [parent for parent in parents if not has_marker(parent)]
    for parent in missing:
        print(f"missing-marker: {parent}")
    return 1 if missing else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="spotlight", description="Keep worktrees/ folders out of Spotlight.")
    commands = parser.add_subparsers(dest="command", required=True)
    ensure = commands.add_parser("ensure", help="write the marker where it is missing")
    ensure.add_argument("--parent", type=Path, help="mark only this existing folder")
    commands.add_parser("check", help="list worktrees/ folders without the marker; writes nothing")
    args = parser.parse_args(argv)

    if args.command == "ensure" and args.parent is not None:
        if not args.parent.is_dir():
            print(f"error: {args.parent} is not a directory", file=sys.stderr)
            return 1
        return _ensure([args.parent])

    root = resolve_repos_root()
    try:
        parents = worktree_parents(root)
    except OSError as exc:
        print(f"error: could not list {root}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    return _ensure(parents) if args.command == "ensure" else _check(parents)


if __name__ == "__main__":
    sys.exit(main())
