#!/usr/bin/env python3
"""#1131 test 33: flow3 `checks.run(..., flow=...)` passes the ticket's queue score to check_queue.slot.

Run with: python3 tests/test_flow3_checks_queue_score.py
"""
import contextlib
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import Harness, REPO_ROOT  # noqa: E402

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-checks-queue-score-"))
os.environ["FLOW3_HOME"] = str(TMP / "flow3home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ.pop("FLOW3_PRIORITY", None)

sys.path.insert(0, str(REPO_ROOT))
from scripts.flow3 import checks  # noqa: E402


class FakeFlow:
    """What queue_score.inputs_for reads: get("repo"/"issue"), events(), path."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True, exist_ok=True)

    def get(self, key: str) -> Any:
        return {"repo": "o/r", "issue": 5}.get(key)

    def events(self) -> List[Dict[str, Any]]:
        return []


calls: List[Dict[str, Any]] = []


def fake_slot(cwd: Any, **kwargs: Any) -> Any:
    calls.append(kwargs)
    return contextlib.nullcontext({})


def main() -> None:
    h = Harness("flow3 checks.run passes the queue score (#1131 test 33)")
    saved = checks.check_queue.slot
    checks.check_queue.slot = fake_slot  # type: ignore[assignment]
    cwd = TMP / "wt"
    cwd.mkdir()
    try:
        checks.run("true", cwd, "full", 30, TMP / "out1.txt", flow=FakeFlow(TMP / "flow"))
        kw = calls[-1] if calls else {}
        sc = kw.get("score")
        h.test_result("33a: with a flow, slot is called once", len(calls) == 1, str(len(calls)))
        h.test_result("33a: slot gets a score mapping with issue == 5",
                      isinstance(sc, dict) and sc.get("issue") == 5, repr(sc))
        h.test_result("33a: slot gets a callable refresh_priority", callable(kw.get("refresh_priority")),
                      repr(kw.get("refresh_priority")))
        checks.run("true", cwd, "full", 30, TMP / "out2.txt")
        kw = calls[-1] if len(calls) == 2 else {"score": "<slot not called>"}
        h.test_result("33b: with no flow, slot is called and gets no score", "score" not in kw, repr(kw))
    finally:
        checks.check_queue.slot = saved  # type: ignore[assignment]
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
