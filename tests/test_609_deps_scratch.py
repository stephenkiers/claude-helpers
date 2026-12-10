"""#609: deps ensure accepts this repo's merge-queue scratch checkout, and nothing else outside the worktree parent."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from _test_harness import Harness  # noqa: E402

h = Harness("DEPS ENSURE IN THE MERGE-QUEUE SCRATCH (#609) TEST SUITE")
test_result = h.test_result

GIT_PREFIX = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false"]
FAKE_NPM = "#!/bin/sh\nmkdir -p node_modules\nexit 0\n"
NPM_LOCK = json.dumps({"lockfileVersion": 3, "packages": {}})
BASE_PACKAGE = json.dumps({"name": "x", "version": "1.0.0", "dependencies": {}})


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        GIT_PREFIX + list(args), cwd=str(cwd), check=True, capture_output=True, text=True
    ).stdout.strip()


@contextmanager
def repo():
    """A temp HOME and a repo at <root>/worktrees/main with an npm lockfile committed."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        home.mkdir()
        main = root / "worktrees" / "main"
        main.mkdir(parents=True)
        git(main, "init", "-b", "main")
        (main / "package.json").write_text(BASE_PACKAGE)
        (main / "package-lock.json").write_text(NPM_LOCK)
        git(main, "add", "-A")
        git(main, "commit", "-m", "init")
        yield root, home, main


def scratch_path_for(home: Path, main: Path) -> Path:
    digest = hashlib.sha256(str((main / ".git").resolve()).encode()).hexdigest()[:16]
    return home / ".claude" / "merge-queue-scratch" / digest / "scratch"


def add_checkout(main: Path, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    git(main, "worktree", "add", "--detach", str(path), "HEAD")
    return path


def run_deps(root: Path, home: Path, worktree: Path, main: Path) -> subprocess.CompletedProcess:
    bin_dir = root / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "npm").write_text(FAKE_NPM)
    (bin_dir / "npm").chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["HOME"] = str(home)
    return subprocess.run(
        [sys.executable, "-m", "scripts.workflow.cli", "deps", "ensure",
         "--worktree", str(worktree), "--main-worktree", str(main)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, env=env,
    )


def stamp_of(checkout: Path) -> Path:
    return Path(git(checkout, "rev-parse", "--absolute-git-dir")) / "claude-helpers" / "deps-stamp.json"


def case(name, body):
    """Run one case, reporting an exception as a failure so the other cases still run."""
    try:
        body()
    except Exception as e:
        test_result(name, False, f"{type(e).__name__}: {e}")


def scratch_is_accepted():
    with repo() as (root, home, main):
        scratch = add_checkout(main, scratch_path_for(home, main))
        proc = run_deps(root, home, scratch, main)
        test_result(
            "deps ensure in this repo's scratch checkout installs",
            proc.returncode == 0 and proc.stdout.strip() == "DEPS: installed",
            f"rc={proc.returncode} out={proc.stdout!r} err={proc.stderr[-300:]!r}",
        )
        test_result(
            "deps ensure writes a stamp in the scratch git dir",
            stamp_of(scratch).is_file(),
            f"no stamp at {stamp_of(scratch)}",
        )


def rejected(name: str, path_for):
    with repo() as (root, home, main):
        checkout = add_checkout(main, path_for(scratch_path_for(home, main)))
        proc = run_deps(root, home, checkout, main)
        test_result(
            name,
            proc.returncode == 1 and "outside the worktree parent" in proc.stdout
            and not stamp_of(checkout).exists(),
            f"rc={proc.returncode} out={proc.stdout!r}",
        )


def scratch_dir_matches_helper():
    from workflow.merge_queue import get_scratch_dir
    from workflow.worktrees import merge_queue_scratch_path

    with repo() as (_root, home, main):
        previous = os.getcwd()
        with patch.dict(os.environ, {"HOME": str(home)}):
            helper = merge_queue_scratch_path(main / ".git")
            test_result(
                "merge_queue_scratch_path is keyed by the common dir hash and creates nothing",
                helper == scratch_path_for(home, main) and not helper.parent.exists(),
                f"helper={helper}",
            )
            os.chdir(main)
            try:
                actual = get_scratch_dir()
            finally:
                os.chdir(previous)
        test_result(
            "get_scratch_dir equals merge_queue_scratch_path for the repo",
            actual == helper,
            f"get_scratch_dir={actual} helper={helper}",
        )


case("deps ensure accepts the scratch checkout", scratch_is_accepted)
case(
    "a sibling of the scratch checkout is still rejected",
    lambda: rejected(
        "a sibling of the scratch checkout is still rejected",
        lambda scratch: scratch.parent / "sibling",
    ),
)
case(
    "another repo's scratch path is still rejected",
    lambda: rejected(
        "another repo's scratch path is still rejected",
        lambda scratch: scratch.parent.parent / hashlib.sha256(b"/another/repo/.git").hexdigest()[:16] / "scratch",
    ),
)
case("get_scratch_dir equals merge_queue_scratch_path", scratch_dir_matches_helper)

h.summarize_and_exit()
