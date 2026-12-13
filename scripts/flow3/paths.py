"""Where Flow v3 keeps its state. Tests point FLOW3_HOME at a temp directory."""

import os
import re
from pathlib import Path

from scripts.workflow import repo_identity

# A path that looks like a test: a file under a test directory, or a test file by its name.
_TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|specs?)/|(^|/)test_[^/]*$|_test\.[^/]+$|\.(test|spec)\.[^/]+$"
                        r"|Tests?\.[^/.]+$")


def is_test_path(path: str) -> bool:
    """True when `path` looks like a test file (under a test directory, or a test file by its name).
    Language-neutral: the same meaning for the flow's protection rules and for the test-line split."""
    return bool(_TEST_PATH.search(path))


def flow_home() -> Path:
    """The state root: $FLOW3_HOME, else ~/.claude/flow3. Created on demand."""
    raw = os.environ.get("FLOW3_HOME")
    root = Path(raw) if raw else Path.home() / ".claude" / "flow3"
    root.mkdir(parents=True, exist_ok=True)
    return root


def config_home() -> Path:
    """
    Where per-repo config kept outside the repo lives: $FLOW3_CONFIG_HOME, else `claude-helpers` beside
    the state root (so ~/.claude/claude-helpers by default). Not created here: reading must not make it.
    """
    return repo_identity.config_home()


def watch_file() -> Path:
    """The shared watcher file: one entry per flow, keyed "<repo>/<flow name>"."""
    return flow_home() / "watch.json"


def repo_dir(repo: str) -> Path:
    """The per-repo state directory, created on demand."""
    if not repo or "/" in repo or repo in (".", ".."):
        raise ValueError("bad repo name: %r" % (repo,))
    path = flow_home() / repo
    path.mkdir(parents=True, exist_ok=True)
    return path
