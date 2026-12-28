#!/usr/bin/env python3
"""Tower view colour: POST /api/view and the snapshot with #rrggbb colours.

Socket-free (TowerApp.handle). Everything runs under a temporary HOME, FLOW3_HOME and TOWER_HOME.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-view-colour-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import server as tower_server  # noqa: E402

TOWER = TMP / "tower"
VIEW = TOWER / "view.json"
PORT = 8789
h = Harness("Tower server: view colour")
(TOWER / "alpha").mkdir()
(TOWER / "alpha" / "control.json").write_text("{}")  # registers the repo
app = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist")
GOOD = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}


def post(body: Dict[str, Any]) -> Tuple[int, Any]:
    s, _, d = app.handle("POST", "/api/view", GOOD, json.dumps(body).encode())
    return s, json.loads(d.decode())


def colours() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The alpha entries of view.repos and repo_meta in a fresh snapshot."""
    s, _, d = app.handle("GET", "/api/snapshot", GOOD, b"")
    assert s == 200, (s, d)
    snap = json.loads(d.decode())
    return snap["view"]["repos"].get("alpha", {}), snap["repo_meta"]["alpha"]


def stored() -> Dict[str, Any]:
    out: Dict[str, Any] = json.loads(VIEW.read_text())["repos"]["alpha"] if VIEW.is_file() else {}
    return out


# ---- T2: a hex colour is stored lowercase, survives a shown-only post, and null removes it ------
s, o = post({"repo": "alpha", "color": "#ABCDEF"})
h.test_result("color='#ABCDEF' -> 200", s == 200, "%s %r" % (s, o))
h.test_result("view.json holds '#abcdef'", stored().get("color") == "#abcdef", repr(stored()))
view, meta = colours()
h.test_result("snapshot view and repo_meta carry '#abcdef'",
              view.get("color") == "#abcdef" and meta["color"] == "#abcdef", "%r %r" % (view, meta))
s, o = post({"repo": "alpha", "shown": False})
h.test_result("a shown-only post leaves the colour unchanged",
              s == 200 and stored() == {"color": "#abcdef", "shown": False}, "%s %r" % (s, stored()))
s, o = post({"repo": "alpha", "color": None})
h.test_result("color=null removes the colour", s == 200 and stored() == {"shown": False}, "%s %r" % (s, stored()))

# ---- T3: malformed hex and CSS-like strings are refused and nothing is written ------------------
# Hand formatting: any rewrite by the server would change these bytes.
VIEW.write_bytes(b'{"repos":{"alpha":{"color":"teal"}}}')
before = VIEW.read_bytes()
BAD = ["#fff", "#12345", "#1234567", "#12345678", "123456", "#gggggg", "#", "##123456", " #123456",
       "#123456 ", "#123456\n", "0x123456", "rgb(1,2,3)", "hsl(0, 0%, 0%)", "var(--repo-red-bg)",
       "url(javascript:alert(1))", "#123456;background:url(x)", "red; color: blue", "transparent", "RED", ""]
MESSAGE = "color must be a palette name, #rrggbb or null"
for bad in BAD:
    s, o = post({"repo": "alpha", "color": bad})
    h.test_result("color=%r -> 400 with the fixed message, view.json unchanged" % bad,
                  s == 400 and o == {"error": MESSAGE} and VIEW.read_bytes() == before, "%s %r" % (s, o))

# ---- T4: hand-edited view.json is canonicalised on read, never rewritten ------------------------
for saved, expected in (("#ABCDEF", "#abcdef"), ("#zzzzzz", None)):
    VIEW.write_bytes(b'{"repos":{"alpha":{"color":"%s"}}}' % saved.encode())
    before = VIEW.read_bytes()
    view, meta = colours()
    if expected is None:
        h.test_result("stored %r is absent from view.repos" % saved, "color" not in view, repr(view))
    else:
        h.test_result("stored %r reads as %r in view.repos" % (saved, expected),
                      view.get("color") == expected, repr(view))
    h.test_result("stored %r gives repo_meta color %r" % (saved, expected), meta["color"] == expected, repr(meta))
    h.test_result("snapshot read of %r does not rewrite view.json" % saved, VIEW.read_bytes() == before)

h.summarize_and_exit()
