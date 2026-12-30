#!/usr/bin/env python3
"""`up` with no --repo says which remembered repo it did not start over a bad control.json, and runs the rest."""

import _test_harness  # noqa: F401  (isolates direct runs)
import io
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-unreadable-cli-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3-home").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import cli, commands, tickets  # noqa: E402
from scripts.tower.flow3cli import Gateway  # noqa: E402

H = Harness("Tower: up with an unreadable control.json")

BAD = b'{"repo_root": "/nowhere", "paused": tr'


class FakeServer:
    """Stands in for TowerServer: never binds."""

    def __init__(self, port: int) -> None:
        self.server_address = ("127.0.0.1", port)
        self.app = SimpleNamespace(token="test-token")
        self.stop = threading.Event()

    def serve_forever(self) -> None:
        self.stop.wait(10)

    def shutdown(self) -> None:
        self.stop.set()

    def server_close(self) -> None:
        pass


def check(name: str, fn: Any) -> None:
    try:
        fn()
        H.test_result(name, True)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def t_bad_repo_is_named_and_the_good_one_ticks() -> None:
    home = TMP / "tower-home"
    root = TMP / "root"
    root.mkdir()
    for repo, issue in (("good", 1), ("broken", 2)):
        commands.submit(repo, "add", {"issue": issue, "title": "Queued"})
    (home / "good" / "control.json").write_text(json.dumps({"repo_root": str(root)}), encoding="utf-8")
    (home / "broken" / "control.json").write_bytes(BAD)

    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["up", "--max-ticks", "1", "--poll-secs", "0"], make_server=FakeServer,
                    gateway_factory=lambda dry: Gateway(dry_run=dry, runner=lambda *a: (0, "", "")),
                    stdout=out, stderr=err)

    assert code == 0, (code, out.getvalue(), err.getvalue())
    skipped = [line for line in out.getvalue().splitlines() if line.startswith("not started: ")]
    assert len(skipped) == 1, out.getvalue()
    assert skipped[0].startswith("not started: broken: ") and "control.json" in skipped[0], skipped
    assert commands.pending("good") == [], "the good repo did not tick"
    assert [t["issue"] for t in tickets.load("good")] == [1], tickets.load("good")
    assert len(commands.pending("broken")) == 1, "the broken repo was started"
    assert (home / "broken" / "control.json").read_bytes() == BAD


check("up names the repo it did not start over control.json, ticks the other, and changes no bad bytes",
      t_bad_repo_is_named_and_the_good_one_ticks)

H.summarize_and_exit()
