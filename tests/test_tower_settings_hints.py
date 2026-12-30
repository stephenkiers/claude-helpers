#!/usr/bin/env python3
"""A bad control.json: the message says what moving the file aside does and is not cut short, `tower up` prints
the same line the start endpoint returns, and a file that stays bad is logged once, not on every tick or poll."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-settings-hints-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3-home").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import cli  # noqa: E402
from scripts.tower.orchestrator import Orchestrator, control_problem  # noqa: E402
from scripts.tower.server import TowerApp  # noqa: E402

H = Harness("Tower: the bad control.json message and its logging")

BAD = b'{"paused": tr'
OPENING = "Cannot start new tickets: Tower cannot tell whether this repo is paused. "
ENDING = "(moving it aside unpauses the repo)"


def check(name: str, fn: Any) -> None:
    try:
        fn()
        H.test_result(name, True)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


class Gateway:
    """Runs nothing; a tick with no tickets or flows sends nothing."""

    def run_detached(self, repo_root: Any, issue: int, title: str, priority: Any, repo: Any = None) -> dict:
        return {"exit": 0, "stdout": "", "stderr": "", "dry_run": False}

    def resume(self, repo: str, issue: int, priority: Any = None, *, auto: bool = False) -> dict:
        return {"exit": 0, "stdout": "", "stderr": "", "dry_run": False}


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def capture() -> Capture:
    handler = Capture()
    logging.getLogger("tower").addHandler(handler)
    return handler


def count(handler: Capture, text: str) -> int:
    return sum(1 for line in handler.lines if text in line)


def t_moving_aside_says_it_unpauses_and_is_not_cut() -> None:
    saved = os.environ["TOWER_HOME"]
    # A long home path, so the message would be cut at the default 300 characters if it were not allowed longer.
    long_home = TMP / ("long-" + "x" * 240)
    try:
        os.environ["TOWER_HOME"] = str(long_home)
        (long_home / "lrepo").mkdir(parents=True)
        (long_home / "lrepo" / "control.json").write_bytes(BAD)
        msg = control_problem("lrepo")
    finally:
        os.environ["TOWER_HOME"] = saved
    assert msg is not None
    assert msg.startswith(OPENING), msg
    assert msg.endswith(ENDING), msg
    assert str(long_home / "lrepo" / "control.json") in msg, msg
    assert len(msg) > 300, len(msg)


def t_up_prints_the_line_the_start_endpoint_returns() -> None:
    (TMP / "tower-home" / "skiprepo").mkdir(parents=True)
    (TMP / "tower-home" / "skiprepo" / "control.json").write_bytes(BAD)
    _pairs, skipped = cli._remembered_repos()
    named = dict(skipped)
    assert "skiprepo" in named, skipped
    assert named["skiprepo"] == control_problem("skiprepo"), named


def t_tick_logs_a_bad_file_once_per_problem() -> None:
    handler = capture()
    try:
        repo = "logrepo"
        path = TMP / "tower-home" / repo / "control.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(BAD)
        orch = Orchestrator(repo, TMP / "root", Gateway(), {"max_running": 3},
                            issue_states=lambda nums: {n: "open" for n in nums})
        now = datetime.now(timezone.utc)
        for _ in range(3):
            orch.tick(now)
        assert count(handler, "not rewritten") == 1, handler.lines
        path.write_text(json.dumps({"paused": False}), encoding="utf-8")
        orch.tick(now)
        path.write_bytes(BAD)
        orch.tick(now)
        assert count(handler, "not rewritten") == 2, handler.lines
    finally:
        logging.getLogger("tower").removeHandler(handler)


def t_view_json_logged_once_per_problem() -> None:
    handler = capture()
    try:
        home = TMP / "view-home"
        home.mkdir()
        (TMP / "dist").mkdir(exist_ok=True)
        (home / "view.json").write_bytes(BAD)
        app = TowerApp(8787, dist_dir=TMP / "dist", home=home)
        for _ in range(3):
            app._view_doc()
        assert count(handler, "view.json cannot be read") == 1, handler.lines
        (home / "view.json").write_text(json.dumps({"repos": {}}), encoding="utf-8")
        app._view_doc()
        (home / "view.json").write_bytes(BAD)
        app._view_doc()
        assert count(handler, "view.json cannot be read") == 2, handler.lines
    finally:
        logging.getLogger("tower").removeHandler(handler)


check("moving the file aside says it unpauses the repo, and the line is not cut", t_moving_aside_says_it_unpauses_and_is_not_cut)
check("tower up prints the same line the start endpoint returns", t_up_prints_the_line_the_start_endpoint_returns)
check("a bad control.json is logged once per problem on tick", t_tick_logs_a_bad_file_once_per_problem)
check("a bad view.json is logged once per problem on each poll", t_view_json_logged_once_per_problem)
H.summarize_and_exit()
