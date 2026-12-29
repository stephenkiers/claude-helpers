#!/usr/bin/env python3
"""T17 (#1513): the gateway's abandon argv for a confirmed Put away, read by the real flow3 command line,
puts a merge-gate flow away. With drop_steps the child has no CLAUDECODE, so the click may drop steps.

No process is started: the runner calls the flow3 CLI in this process with the child's environment.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-flow3cli-put-away-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
for name in ("CLAUDECODE", "FLOW3_ROLE"):  # the suite may itself run inside a Claude session
    os.environ.pop(name, None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, human_steps as hs, provider  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import flow3cli  # noqa: E402

H = Harness("Tower #1513: flow3 gateway, put away")
REPO = "repo-p"


def merge_gate_flow(issue: int, *steps: str) -> FlowDir:
    flow = FlowDir.create(REPO, issue, "Ticket", TMP / "no-root")
    flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate", stop=None))
    if steps:
        body = "Work.\n\n## Human steps\n" + "".join("- [ ] %s\n" % s for s in steps)
        hs.sync(flow, provider.Issue(number=issue, title="Ticket", body=body, state="open", depends_on=()))
    return flow


def run_cli(argv: List[str], stdin_bytes: Any, env: Dict[str, str], timeout: Any, cwd: Any) -> Tuple[int, str, str]:
    """A gateway runner: `flow3 ...` in this process, seeing exactly the child's environment."""
    assert argv[:3] == ["python3", "-m", "scripts.flow3"], argv
    saved, out = dict(os.environ), io.StringIO()
    os.environ.clear()
    os.environ.update(env)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(argv[3:], stages={})
    except SystemExit as exc:
        code = exc.code
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return (code, out.getvalue(), "")


def moved(flow: FlowDir) -> List[Path]:
    return list((TMP / "flow3-home" / "_abandoned" / REPO).glob(flow.name + "-*"))


def put_away(flow: FlowDir, issue: int, **options: Any) -> None:
    """What Tower sends once a person confirms: yes, plus the token of the summary they looked at."""
    from scripts.flow3 import put_away as core
    token = core.summary(flow)["token"]
    gateway = flow3cli.Gateway(dry_run=False, runner=run_cli)
    result = gateway.abandon(REPO, issue, yes=True, expect=token, **options)
    assert result["exit"] == 0, result
    assert not flow.path.exists() and len(moved(flow)) == 1, result


def t_confirmed_argv_puts_a_merge_gate_flow_away() -> None:
    put_away(merge_gate_flow(100), 100)


def t_drop_steps_runs_without_claudecode() -> None:
    flow = merge_gate_flow(101, "Sign the form")
    os.environ["CLAUDECODE"] = "1"  # Tower itself may have been started from a Claude session
    try:
        put_away(flow, 101, drop_steps=True)
    finally:
        os.environ.pop("CLAUDECODE", None)
    assert [s.status for s in hs.load(FlowDir(moved(flow)[0])).steps] == ["dropped"]


def t_close_issue_adds_the_flag_and_the_long_limit() -> None:
    seen: List[Tuple[List[str], Any]] = []

    def record(argv: List[str], stdin_bytes: Any, env: Dict[str, str], timeout: Any, cwd: Any) -> Tuple[int, str, str]:
        seen.append((argv, timeout))
        return (0, "", "")

    gateway = flow3cli.Gateway(dry_run=False, runner=record)
    gateway.abandon(REPO, 7, yes=True)
    gateway.abandon(REPO, 7, yes=True, close_issue=True)
    assert "--close-issue" not in seen[0][0], seen
    assert "--close-issue" in seen[1][0] and seen[1][1] == gateway.answer_timeout, seen


def t_a_failed_close_is_not_plain_success() -> None:
    from scripts.tower import orchestrator
    stdout = "Abandoned x.\nIssue #7 could not be closed and is still open: offline\n"
    out = orchestrator._close_outcome({"ok": True, "error": None, "gateway": {"stdout": stdout}})
    assert out["ok"] is False and "was put away" in out["error"] and "offline" in out["error"], out
    fine = {"ok": True, "error": None, "gateway": {"stdout": "Issue #7 was closed.\n"}}
    assert orchestrator._close_outcome(fine) == fine


for label, test in (("a failed close is not plain success", t_a_failed_close_is_not_plain_success),
                    ("T17: the confirmed argv puts a merge-gate flow away", t_confirmed_argv_puts_a_merge_gate_flow_away),
                    ("T17: drop_steps drops the steps, without CLAUDECODE", t_drop_steps_runs_without_claudecode),
                    ("close_issue adds --close-issue and the long limit",
                     t_close_issue_adds_the_flag_and_the_long_limit)):
    try:
        test()
        H.test_result(label, True)
    except Exception as exc:  # noqa: BLE001
        H.test_result(label, False, "%s: %s" % (type(exc).__name__, exc))

H.summarize_and_exit()
