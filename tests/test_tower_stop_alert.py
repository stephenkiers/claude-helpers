#!/usr/bin/env python3
"""StopAlerter: first poll sends one summary, later polls announce each new stop once."""
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _test_harness import Harness  # noqa: E402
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


def loop_titles(snaps):
    """Run the real cli._alert_loop over ``snaps`` and return the notification titles it sent."""
    titles = []
    feed = iter(snaps)

    class App:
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


def with_view(snap, view):
    return dict(snap, view=view)


two = board(1)
two["needs"]["entries"].append(dict(stop(2), repo="beta", flow="b2"))
beta_hidden = {"repos": {"beta": {"shown": False}, "alpha": {"shown": True}}}
titles = loop_titles([with_view(board(), beta_hidden), with_view(two, beta_hidden)])
h.test_result("the loop alerts for a shown repo and not for one hidden in view.json",
              len(titles) == 1 and "#1" in titles[0], str(titles))
titles = loop_titles([with_view(board(1), {"repos": {"alpha": {"shown": False}}})])
h.test_result("the loop sends nothing when the only waiting repo is hidden", titles == [], str(titles))
for bad in (None, [], {}, {"repos": None}, {"repos": {"alpha": None}}, {"repos": {"alpha": {"shown": None}}}):
    titles = loop_titles([with_view(board(1), bad)])
    h.test_result("a view of %r hides nothing" % (bad,), len(titles) == 1, str(titles))
titles = loop_titles([board(1)])
h.test_result("a snapshot with no view key still alerts", len(titles) == 1, str(titles))
h.summarize_and_exit()
