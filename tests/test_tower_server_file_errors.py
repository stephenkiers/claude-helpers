#!/usr/bin/env python3
"""Tower's snapshot names damaged settings files and the folders a copied command may use (#1564)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-file-errors-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

TOWER = TMP / "tower"
VIEW = TOWER / "view.json"
CONTROL = TOWER / "alpha" / "control.json"
VIEW_TEXT = "Tower can't read its view settings (view.json), so they are shown with defaults."
CONTROL_TEXT = ("The pause setting for alpha can't be read (control.json). "
                "Tower starts no new tickets for it until the file is fixed.")
h = Harness("Tower damaged settings files and known folders")

WORKTREE = TMP / "wt" / "alpha-1"
GONE = TMP / "wt" / "alpha-2"
for issue, folder in ((1, WORKTREE), (2, GONE)):
    folder.mkdir(parents=True)
    flow = FlowDir.create("alpha", issue, "Ticket %d" % issue, TMP / "root")
    flow.set_flow_state(FlowState(stage="plan", status="waiting_human"))
    flow.set("worktree", str(folder))
    flow.event("start", note="fake")
shutil.rmtree(GONE)
CONTROL.parent.mkdir()


def snapshot() -> Dict[str, Any]:
    """A snapshot from a new app, so nothing is cached between cases."""
    return tower_server.TowerApp(8787, dist_dir=TMP / "dist").snapshot()


first = snapshot()
h.test_result("missing files are not damaged", first["file_errors"] == [], str(first["file_errors"]))

paths = first["paths"]
h.test_result("Tower's home and its code are listed",
              paths.get("tower_home") == str(TOWER) and paths.get("helpers") == str(ROOT), str(paths))
h.test_result("only the worktree that still exists is listed",
              paths["tickets"].get("alpha") == {"1": str(WORKTREE)}, str(paths["tickets"]))
listed = [paths["tower_home"], paths["helpers"], *paths["repos"].values(),
          *(p for found in paths["tickets"].values() for p in found.values())]
h.test_result("every listed folder is absolute and exists",
              all(os.path.isabs(p) and os.path.isdir(p) for p in listed), str(listed))

DAMAGE = {"invalid JSON": b'{"paused": tru', "a list": b"[1]", "non-UTF-8": b'{"paused": "\xff"}'}
for path, text in ((VIEW, VIEW_TEXT), (CONTROL, CONTROL_TEXT)):
    for name, raw in DAMAGE.items():
        path.write_bytes(raw)
        found = snapshot()["file_errors"]
        h.test_result("%s: %s gives one notice with its path" % (path.name, name),
                      [(e["path"], e["message"]) for e in found] == [(str(path), text)], str(found))
        h.test_result("%s: %s is left as it was" % (path.name, name), path.read_bytes() == raw)
    path.write_bytes(b"{}")
    if os.geteuid() != 0:  # root reads a file whatever its mode
        path.chmod(0)
        found = snapshot()["file_errors"]
        path.chmod(0o600)
        h.test_result("%s: a file that can't be opened gives one notice" % path.name,
                      [(e["path"], e["message"]) for e in found] == [(str(path), text)], str(found))
    found = snapshot()["file_errors"]
    h.test_result("%s: a good file gives none" % path.name, found == [], str(found))
    path.unlink()

h.summarize_and_exit()
