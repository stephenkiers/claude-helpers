#!/usr/bin/env python3
"""plan_check_run: the key and digest equal validate's for the same worktree and mode; validate's report is unchanged."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from workflow.checks import plan_check_run, validate  # noqa: E402
from workflow.models import record_filename_hash  # noqa: E402
from _test_harness import Harness  # noqa: E402

for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]

EXTRA_KEYS = frozenset({
    "schema_version", "mode_requested", "mode_executed", "fell_back_to_full",
    "cache", "satisfied_by", "changed_files_source", "command", "timeout_secs",
})
TO_DICT_KEYS = frozenset({"results", "all_passed", "failed_at", "planned", "executed", "skipped", "status"})

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env={**os.environ, **_GIT_ENV},
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _fixture_clone(root, cache_commands):
    seed = root / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / ".claude").mkdir()
    (seed / ".claude" / ".gitignore").write_text("check-records/\nrepo-cache.json\n")
    (seed / "README.md").write_text("base\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    origin = root / "origin.git"
    _git(root, "clone", "-q", "--bare", str(seed), str(origin))
    work = root / "work"
    _git(root, "clone", "-q", str(origin), str(work))
    _git(work, "checkout", "-q", "-b", "feature")
    (work / "feature.txt").write_text("one\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "feature")
    (work / ".claude" / "repo-cache.json").write_text(
        json.dumps({"version": 1, "commands": cache_commands}) + "\n"
    )
    return work


if __name__ == "__main__":
    h = Harness("Optimistic check plan")

    for mode in ("minimum", "full"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = _fixture_clone(root, {"check": "true", "check_minimum": "true"})
            plan = plan_check_run(work, mode)
            h.test_result(
                f"plan_check_run({mode}) returns a plan with a key, digest and tree",
                not isinstance(plan, dict) and plan.key is not None and plan.digest and plan.tree,
                f"plan={plan!r}",
            )
            if isinstance(plan, dict) or plan.key is None:
                continue
            report = validate(work, mode=mode)
            records = sorted(p.stem for p in (work / ".claude" / "check-records").glob("*.json"))
            h.test_result(
                f"plan key for {mode} is the key validate wrote its record under",
                records == [record_filename_hash(plan.key)],
                f"records={records} plan_stem={record_filename_hash(plan.key)}",
            )
            again = validate(work, mode=mode)
            h.test_result(
                f"validate({mode}) hits the record named by the plan key",
                again.get("cache") == "hit" and again.get("satisfied_by") == record_filename_hash(plan.key),
                f"again={again!r}",
            )
            h.test_result(
                f"plan digest for {mode} is stable across a second plan of the same worktree",
                plan_check_run(work, mode).digest == plan.digest,
            )
            h.test_result(
                f"validate({mode}) report keeps its fields",
                set(report.keys()) == TO_DICT_KEYS | EXTRA_KEYS
                and report.get("mode_executed") == mode
                and report.get("mode_requested") == mode
                and report.get("fell_back_to_full") is False
                and report.get("cache") == "miss"
                and report.get("status") == "passed",
                f"report={report!r}",
            )

    h.summarize_and_exit()
