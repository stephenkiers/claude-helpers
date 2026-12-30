#!/usr/bin/env python3
"""StopAlerter: first poll sends one summary, later polls announce each new stop once."""
import json
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402
from scripts.flow3.tower_view import default_filter  # noqa: E402
from scripts.tower import cli, stop_alert  # noqa: E402
from scripts.tower.stop_alert import StopAlerter  # noqa: E402

h = Harness("Tower stop alert")


def stop(issue, since="t1", kind="problem"):
    return {"kind": kind, "repo": "alpha", "issue": issue, "flow": "f%d" % issue, "since": since,
            "stage": "implement", "reason": "check failed"}


sent = []
a = StopAlerter(lambda t, b: sent.append((t, b)))
h.test_result("no stops sends nothing", a.poll([]) == 0 and sent == [], str(sent))
h.test_result("a question alerts too", a.poll([stop(1, kind="decision")]) == 1 and len(sent) == 1, str(sent))
sent.clear()
a = StopAlerter(lambda t, b: sent.append((t, b)))
n = a.poll([stop(1), stop(2)])
h.test_result("the first poll sends one summary for existing stops", n == 2 and len(sent) == 1, str(sent))
sent.clear()
h.test_result("an unchanged stop is not announced again", a.poll([stop(1), stop(2)]) == 0 and not sent, str(sent))
h.test_result("a new stop is announced once", a.poll([stop(1), stop(2), stop(3)]) == 1 and len(sent) == 1
              and "#3" in sent[0][0], str(sent))
a.poll([stop(1)])
sent.clear()
h.test_result("a stop that cleared and returned is announced again", a.poll([stop(1), stop(2)]) == 1, str(sent))

# A repo hidden and shown again brings back several items at once: one summary, not one alert each.
sent.clear()
a = StopAlerter(lambda t, b: sent.append((t, b)))
a.poll([stop(1)])
sent.clear()
a.poll([stop(1)])  # repo beta is hidden: it shows no entries
n = a.poll([stop(1)] + [dict(stop(i), repo="beta", flow="b%d" % i) for i in range(1, 5)])
h.test_result("a repo shown again with several items sends one summary", n == 4 and len(sent) == 1
              and "4 tickets" in sent[0][0], str(sent))

class _Done(BaseException):
    """Ends the otherwise endless alert loop once the snapshots run out."""


def loop_titles(snaps, tower_home=None):
    """Run the real cli._alert_loop over ``snaps``, with the filters in ``tower_home``, and return the notification titles it sent."""
    titles = []
    feed = iter(snaps)

    class App:
        home = tower_home or Path(temp_dir(prefix="tower-stop-alert-"))

        def snapshot(self):
            try:
                return next(feed)
            except StopIteration:
                raise _Done from None

    with mock.patch.object(stop_alert, "StopAlerter",
                           lambda: StopAlerter(lambda t, b: titles.append(t))), \
            mock.patch.object(cli.time, "sleep", lambda _secs: None):
        try:
            cli._alert_loop(App(), 5.0)
        except _Done:
            pass
    return titles


def board(*issues, errors=(), unreadable=()):
    return {"needs": {"entries": [stop(i) for i in issues]},
            "repo_errors": {r: "boom" for r in errors},
            "flows": {"alpha": [{"name": "f%d" % i, "status": "unreadable"} for i in unreadable]}}


# More failed passes than GRACE_POLLS, so only the failure report can keep the stops remembered.
long_run = stop_alert.GRACE_POLLS + 1
titles = loop_titles([board(1, 2)] + [board(errors=["alpha"])] * long_run + [board(1, 2)])
h.test_result("the loop keeps a failed repo's stops, so they are not announced again", len(titles) == 1,
              str(titles))
titles = loop_titles([board(1, 2)] + [board(2, unreadable=[1])] * long_run + [board(1, 2)])
h.test_result("the loop keeps an unreadable flow's stop, so it is not announced again", len(titles) == 1,
              str(titles))
titles = loop_titles([board(1, 2), board(2), board(1, 2)])
h.test_result("the loop still forgets a stop that cleared on a good read", len(titles) == 2, str(titles))


def home_with(**files):
    """A new Tower home holding ``view.json`` and ``views.json`` as given."""
    home = Path(temp_dir(prefix="tower-stop-alert-"))
    for name, doc in files.items():
        (home / (name + ".json")).write_text(json.dumps(doc))
    return home


def views_doc(repos, version=1):
    return {"version": version, "filters": [dict(default_filter(), repos=repos)]}


two = board(1)
two["needs"]["entries"].append(dict(stop(2), repo="beta", flow="b2"))
beta_hidden = {"repos": {"beta": {"shown": False}, "alpha": {"shown": True}}}
titles = loop_titles([board(), two], home_with(view=beta_hidden))
h.test_result("with no views.json the loop alerts for a shown repo and not for one hidden in view.json",
              len(titles) == 1 and "#1" in titles[0], str(titles))
titles = loop_titles([board(1)], home_with(view={"repos": {"alpha": {"shown": False}}}))
h.test_result("the loop sends nothing when the only waiting repo is hidden", titles == [], str(titles))
for bad in (None, [], {}, {"repos": None}, {"repos": {"alpha": None}}, {"repos": {"alpha": {"shown": None}}}):
    titles = loop_titles([board(1)], home_with(view=bad))
    h.test_result("a view.json of %r hides nothing" % (bad,), len(titles) == 1, str(titles))
titles = loop_titles([board(), two], home_with(views=views_doc(["alpha"])))
h.test_result("the loop alerts only for the Default filter's repos", len(titles) == 1 and "#1" in titles[0], str(titles))
titles = loop_titles([board(1)], home_with(views=views_doc(["beta"])))
h.test_result("the loop sends nothing for a repo not in the Default filter", titles == [], str(titles))
alpha_muted = {"repos": {"alpha": {"shown": False}}}
for label, doc in (("Default with all repos", views_doc(None)), ("a newer file", views_doc(["beta"], 2)),
                   ("an unreadable file", {"version": 1})):
    titles = loop_titles([board(1)], home_with(view=alpha_muted, views=doc))
    h.test_result("%s hides nothing, whatever view.json says" % label, len(titles) == 1, str(titles))
with mock.patch.object(cli, "log") as logged:
    loop_titles([board(1)] * 3, home_with(views=views_doc(["beta"], 2)))
said = [c.args[0] % c.args[1:] for c in logged.warning.call_args_list]
h.test_result("a filters file that cannot be used is logged once, with the reason", said == [
    "tower: the saved filters can't be used (version 2, this Tower reads up to version 1), so alerts cover every repo"],
    repr(said))
titles = loop_titles([board(1)])
h.test_result("a snapshot with no view key still alerts", len(titles) == 1, str(titles))
h.summarize_and_exit()
