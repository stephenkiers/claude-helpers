#!/usr/bin/env python3
"""Tests for scripts/flow3/account.py and its use by the runner (#1537). No real model is called.

Run with: python3 tests/test_flow3_account.py
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import Harness, REPO_ROOT  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

sys.path.insert(0, str(REPO_ROOT))
from scripts.flow3 import account, heal, runner  # noqa: E402
from scripts.flow3.types import CallSpec  # noqa: E402

# Records the login variable it was launched with, then answers like a successful call.
STUB = """#!%s
import json, os, sys
open(os.environ["STUB_LOG"], "a").write(os.environ.get("CLAUDE_CONFIG_DIR", "<unset>") + "\\n")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "s1",
                  "structured_output": {"n": 1}}))
""" % sys.executable

SCHEMA: Dict[str, Any] = {"type": "object", "properties": {"n": {"type": "number"}}, "required": ["n"]}


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args), cwd=str(cwd),
                   check=True, capture_output=True)


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "commit", "-q", "--allow-empty", "-m", "base")
    return path


class Sink:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.count = 0

    def next_call_dir(self, role: str) -> Path:
        self.count += 1
        d = self.root / ("%03d-%s" % (self.count, role))
        d.mkdir(parents=True)
        return d

    def event(self, kind: str, **fields: Any) -> None:
        pass


def main() -> None:
    h = Harness("flow3 account")
    tmp = Path(temp_dir(prefix="flow3-account-")).resolve()
    prefs = Path.home() / ".claude" / "preferences.yaml"
    prefs.parent.mkdir(parents=True, exist_ok=True)
    stub = tmp / "claude"
    stub.write_text(STUB)
    stub.chmod(0o755)
    log = tmp / "stub.log"
    os.environ.update(FLOW3_CLAUDE_BIN=str(stub), FLOW3_HOME=str(tmp / "home"), STUB_LOG=str(log))
    os.environ.pop("CLAUDE_CONFIG_DIR", None)

    work_dir, inner_dir = tmp / "cfg-work", tmp / "cfg-inner"
    work_dir.mkdir()
    inner_dir.mkdir()
    mapped = make_repo(tmp / "work" / "proj")
    inner = make_repo(tmp / "work" / "inner" / "proj")
    other = make_repo(tmp / "other" / "proj")
    sibling = make_repo(tmp / "work-not" / "proj")
    outside_wt = tmp / "elsewhere" / "wt"
    git(mapped, "worktree", "add", "-q", "--detach", str(outside_wt))
    link = tmp / "link"
    link.symlink_to(tmp / "work")

    def spec(cwd: Path) -> CallSpec:
        return CallSpec(role="judge", prompt="p", schema=SCHEMA, cwd=cwd)

    def launched(cwd: Path, inherited: Optional[str] = None) -> str:
        log.write_text("")
        if inherited is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = inherited
        result = runner.run(spec(cwd))
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        return log.read_text().strip() if result.ok else "failed: %s" % result.stderr

    # no mapping: whatever was inherited passes through
    h.test_result("no preferences file: unset stays unset", launched(mapped) == "<unset>")
    h.test_result("no preferences file: inherited value kept", launched(mapped, "/x") == "/x")

    prefs.write_text("profile_repo: /somewhere\n# claude_config_dirs:\n#   /ignored: /ignored\n"
                     "claude_config_dirs:  # logins\n\n  %s: %s   # work\n  \"%s\": \"%s\"\nrepos_root: /r\n"
                     % (tmp / "work", work_dir, tmp / "work" / "inner", inner_dir))

    h.test_result("mapped repo gets its login", launched(mapped) == str(work_dir), launched(mapped))
    h.test_result("longest prefix wins", launched(inner) == str(inner_dir))
    h.test_result("a worktree outside the folder counts as its repo", launched(outside_wt) == str(work_dir))
    h.test_result("a symlinked path resolves", launched(link / "proj") == str(work_dir))
    h.test_result("a folder sharing only a name prefix does not match", launched(sibling) == "<unset>")
    h.test_result("unmapped repo: unset", launched(other) == "<unset>")
    h.test_result("unmapped repo drops a leftover mapped login", launched(other, str(work_dir)) == "<unset>")
    h.test_result("unmapped repo keeps a login set on purpose", launched(other, "/x") == "/x")
    h.test_result("mapped repo overrides an inherited login", launched(mapped, "/x") == str(work_dir))
    h.test_result("the driver's own environment is not changed", "CLAUDE_CONFIG_DIR" not in os.environ)

    # the call record names the login
    sink = Sink(tmp / "calls")
    result = runner.run(spec(mapped), flow=sink)  # type: ignore[arg-type]
    meta = json.loads((tmp / "calls" / "001-judge" / "meta.json").read_text())
    h.test_result("meta.json records the config dir", result.ok and meta["config_dir"] == str(work_dir), repr(meta))

    # a usage limit belongs to one login
    runner.note_limit(time.time() + 600, mapped)
    h.test_result("limit holds for the same login", runner.limit_wait_remaining(mapped) > 500
                  and runner.limit_wait_remaining(outside_wt) > 500)
    h.test_result("limit does not hold for other logins", runner.limit_wait_remaining(other) == 0.0
                  and runner.limit_wait_remaining(inner) == 0.0 and runner.limit_wait_remaining() == 0.0)
    runner.note_limit(time.time() + 600, other)
    h.test_result("default login uses the shared file", (tmp / "home" / "limit.json").is_file()
                  and runner.limit_wait_remaining() > 500)

    # a mapping that cannot be applied fails the call; it never runs on another login
    shutil.rmtree(str(inner_dir))
    log.write_text("")
    started = time.time()
    result = runner.run(spec(inner))
    h.test_result("missing config dir: fails without waiting out another login's limit", time.time() - started < 60)
    failure = heal.classify_call(result, spec(inner))
    h.test_result("missing config dir: nothing is launched", not result.ok and log.read_text() == ""
                  and str(inner_dir) in result.stderr, repr(result))
    h.test_result("missing config dir: not retried", failure is not None
                  and bool(failure.detail.get("no-retry")) and str(inner_dir) in failure.reason, repr(failure))
    for label, text in (("relative path", "claude_config_dirs:\n  work: /x\n"),
                        ("entry without a value", "claude_config_dirs:\n  /work:\n"),
                        ("inline form", "claude_config_dirs: {/a: /b}\n")):
        prefs.write_text(text)
        try:
            account.config_dir(mapped)
            h.test_result("%s is refused" % label, False)
        except account.AccountError:
            h.test_result("%s is refused" % label, True)

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
