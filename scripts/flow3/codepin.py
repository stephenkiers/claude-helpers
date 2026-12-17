"""
Pinning a driving process to the code it started with.

The driver runs from the helpers checkout. A flow can run for an hour, and the checkout can be updated in that
time (a pull after a merge). Modules imported later, and files read from the checkout at call time, would then
come from the new code while the rest of the process is old. `preload` loads all of it at the start, so an update
cannot change a running driver; `checkout_head` records which commit it started on, and `stop_note` says so on a
stop from an unexpected error when the checkout moved.
"""

import importlib
import pkgutil
import subprocess
from pathlib import Path
from typing import Dict, List

from scripts.flow3.detach import CHECKOUT_ROOT
from scripts.workflow import repo_identity

# Modules imported inside functions only, outside scripts.flow3 (the walk below finds every scripts.flow3 module).
EXTRA_MODULES = ("scripts.workflow.merge_queue", "scripts.workflow.gate_reuse")
# Directories read from the checkout at call time, and the file suffixes kept from each.
PINNED_DIRS = ((CHECKOUT_ROOT / "prompts" / "flow3", (".md",)),
               (CHECKOUT_ROOT / "reviewers", (".yaml", ".md")))
_HEAD_TIMEOUT_S = 10

_files: Dict[Path, str] = {}


def preload() -> List[str]:
    """Import every scripts.flow3 module and EXTRA_MODULES, then hold the PINNED_DIRS files in memory.

    Returns the names of the modules that could not be imported. Never raises: a failed import or an unreadable
    file is left to load on demand, as it would without the preload.
    """
    failed: List[str] = []
    names: List[str] = []
    try:
        package = importlib.import_module("scripts.flow3")
        names = [m.name for m in pkgutil.walk_packages(package.__path__, "scripts.flow3.", onerror=failed.append)]
    except Exception:
        failed.append("scripts.flow3")
    for name in sorted(names) + list(EXTRA_MODULES):
        if name.rsplit(".", 1)[-1] == "__main__":
            continue  # running it would start the command line
        try:
            importlib.import_module(name)
        except Exception:
            failed.append(name)
    for directory, suffixes in PINNED_DIRS:
        _pin_dir(directory, suffixes)
    return failed


def _pin_dir(directory: Path, suffixes: tuple) -> None:
    try:
        paths = [p for p in directory.iterdir() if p.suffix in suffixes and p.is_file()]
    except OSError:
        return
    for path in paths:
        try:
            _files[path.resolve()] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            pass


def read_text(path: Path) -> str:
    """The file's text as preloaded, else read from disk now (a process that never preloaded reads as before)."""
    pinned = _files.get(Path(path).resolve())
    return pinned if pinned is not None else Path(path).read_text(encoding="utf-8")


def is_file(path: Path) -> bool:
    """True when the file was preloaded or exists on disk now."""
    return Path(path).resolve() in _files or Path(path).is_file()


def clear() -> None:
    """Forget the preloaded files (for tests)."""
    _files.clear()


def checkout_head() -> str:
    """The checkout's current commit, or "" when git cannot read it. Never raises."""
    head = repo_identity.head_from_files(CHECKOUT_ROOT)
    if head is not None:
        return head
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(CHECKOUT_ROOT), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True,
                              timeout=_HEAD_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def updated_during_run(start_head: str, head_now: str) -> bool:
    """True only when both commits are known and differ."""
    return bool(start_head) and bool(head_now) and start_head != head_now


def stop_note(start_head: str, head_now: str) -> str:
    """The sentence added to an unexpected-error stop when the checkout moved during the run, else ""."""
    if not updated_during_run(start_head, head_now):
        return ""
    return (" (the driver's code was updated during the run, from %s to %s; a resume runs this stage on the new "
            "code)" % (start_head[:12], head_now[:12]))
