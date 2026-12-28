#!/usr/bin/env python3
"""T30 (#1292): the gateway's step_done sends the pasted result on stdin, never in argv, and the
child environment has no CLAUDECODE (flow3 would otherwise take Tower for a Claude session).

No real flow3 process is started: the runner is a fake.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path
from typing import Any, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-flow3cli-steps-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import flow3cli  # noqa: E402

H = Harness("Tower #1292: flow3 gateway, human steps")

# A leading dash, quotes, shell syntax, newlines and non-ASCII: must arrive on stdin untouched.
RESULT = '--confirmed id-4471 "quoted" $HOME `uname`\nhttps://example.test/cb?x=1\nend\u00e9'
STEP = "abc123def456"


def t_step_done_result_on_stdin_and_no_claudecode() -> None:
    calls: List[Tuple[Any, ...]] = []

    def runner(argv: Any, stdin_bytes: Any, env: Any, timeout: Any, cwd: Any) -> Tuple[int, str, str]:
        calls.append((argv, stdin_bytes, env))
        return (0, "", "")

    before = os.environ.get("CLAUDECODE")
    os.environ["CLAUDECODE"] = "1"  # Tower itself may have been started from a Claude session
    try:
        flow3cli.Gateway(dry_run=False, runner=runner).step_done("alpha", 12, STEP, RESULT)
    finally:
        if before is None:
            os.environ.pop("CLAUDECODE", None)
        else:
            os.environ["CLAUDECODE"] = before

    assert len(calls) == 1, calls
    argv, stdin, env = calls[0]
    assert argv[:3] == ["python3", "-m", "scripts.flow3"], argv
    for word in ("step", "done", "12", STEP):
        assert word in argv, (word, argv)
    assert stdin is not None and stdin.rstrip(b"\n") == RESULT.encode("utf-8"), repr(stdin)
    for fragment in ("id-4471", "quoted", "example.test", "uname"):
        assert not any(fragment in a for a in argv), (fragment, argv)
    assert "--confirmed" not in argv, argv
    assert "CLAUDECODE" not in env, env.get("CLAUDECODE")


try:
    t_step_done_result_on_stdin_and_no_claudecode()
    H.test_result("T30: step_done passes the result on stdin only, without CLAUDECODE", True)
except Exception as exc:  # noqa: BLE001
    H.test_result("T30: step_done passes the result on stdin only, without CLAUDECODE", False,
                  "%s: %s" % (type(exc).__name__, exc))


def t_step_prompt_puts_positionals_after_dashdash() -> None:
    """F21: a step id that reads as a flag cannot become an option, and the real parser reads the argv back."""
    from scripts.flow3 import cli
    calls: List[Tuple[Any, ...]] = []

    def runner(argv: Any, stdin_bytes: Any, env: Any, timeout: Any, cwd: Any) -> Tuple[int, str, str]:
        calls.append(argv)
        return (0, "", "")

    flow3cli.Gateway(dry_run=False, runner=runner).step_prompt("alpha", 12, STEP)
    argv = calls[0]
    assert "--" in argv and argv.index("--") < argv.index("12") < argv.index(STEP), argv
    assert argv.index("--repo") < argv.index("--"), argv
    parsed = cli._parser().parse_args(argv[3:])
    assert parsed.issue == 12 and parsed.step_id == STEP and parsed.repo == "alpha", parsed
    flow3cli.Gateway(dry_run=False, runner=runner).step_prompt("alpha", 12, "--help")
    parsed = cli._parser().parse_args(calls[1][3:])
    assert parsed.step_id == "--help", parsed  # read as the (refused) id, not as a flag


try:
    t_step_prompt_puts_positionals_after_dashdash()
    H.test_result("F21: step prompt passes -- before the positionals", True)
except Exception as exc:  # noqa: BLE001
    H.test_result("F21: step prompt passes -- before the positionals", False, "%s: %s" % (type(exc).__name__, exc))

H.summarize_and_exit()
