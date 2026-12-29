#!/usr/bin/env python3
"""T15: flow.yaml `deps.strict_closed` is a bool defaulting to True; anything else is a ConfigError.
Also doctor's dependency lines (#1197)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-doctor-deps-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import provider, repoconfig, tickets  # noqa: E402
from scripts.flow3.repoconfig import ConfigError  # noqa: E402

h = Harness("Flow v3 repo config deps.strict_closed")

BASE = 'provider: local\ncheck:\n  full: "true"\n'


def strict(text):
    return repoconfig.parse(BASE + text).deps_strict_closed


def raises(text):
    try:
        repoconfig.parse(BASE + text)
    except ConfigError:
        return True
    return False


def t15():
    h.test_result("T15 absent deps -> True", strict("") is True)
    h.test_result("T15 deps without strict_closed -> True", strict("deps: {}\n") is True)
    h.test_result("T15 strict_closed true -> True", strict("deps:\n  strict_closed: true\n") is True)
    h.test_result("T15 strict_closed false -> False", strict("deps:\n  strict_closed: false\n") is False)
    for label, text in (("string 'false'", "deps:\n  strict_closed: 'false'\n"),
                        ("number 0", "deps:\n  strict_closed: 0\n"),
                        ("number 1", "deps:\n  strict_closed: 1\n"),
                        ("deps a list", "deps: [strict_closed]\n"),
                        ("deps a string", "deps: nope\n")):
        h.test_result("T15 %s -> ConfigError" % label, raises(text))
    cfg = repoconfig.clamp_in_repo(repoconfig.parse(BASE + "deps:\n  strict_closed: false\n"))
    h.test_result("T15 strict_closed is not reported as ignored",
                  not any("strict_closed" in key for key, _ in cfg.ignored) and cfg.deps_strict_closed is False,
                  str(cfg.ignored))


class DoctorProvider:
    """Only what doctor's dependency check calls. Records the issues whose body was read."""

    def __init__(self, links, fail_states=False):
        self.links, self.fail_states, self.read = links, fail_states, []

    def issue_states(self, numbers):
        if self.fail_states:
            raise provider.ProviderError("states down")
        return {n: "open" for n in numbers}

    def get_issue(self, number):
        self.read.append(number)
        return provider.Issue(number, "t", "Body.", "open", ())

    def blocked_by(self, number):
        return self.links.get(number, [])

    def sub_issues(self, number):
        return []


def doctor(name, rows, prov):
    path = tickets.registry_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([dict({"title": "t", "source": "tower", "state": "queued"}, **r) for r in rows]))
    repoconfig.repo_name = lambda root: name
    provider.for_repo = lambda root, cfg: prov
    return repoconfig._deps_lines(TMP, repoconfig.parse(BASE))


def doctor_cases():
    epic = {"issue": 1, "kind": "epic", "requires": [8], "requires_source": {"8": "github-link"}}
    lines = doctor("o.clean", [epic], DoctorProvider({1: [8]}))
    h.test_result("doctor: a stored github-link edge on an epic is no conflict", lines == [], repr(lines))
    lines = doctor("o.unstored", [epic], DoctorProvider({1: [8, 9]}))
    h.test_result("doctor: an unstored blocked-by link is reported",
                  lines == ["WARN deps: #1: #9 is in github-link but not stored"], repr(lines))
    prov = DoctorProvider({2: [9]})
    lines = doctor("o.done", [{"issue": 2, "state": "done", "requires": [8]}], prov)
    h.test_result("doctor: a done row is not read and not warned about", prov.read == [] and lines == [],
                  repr((prov.read, lines)))
    lines = doctor("o.down", [{"issue": 3, "requires": [8]}], DoctorProvider({3: [8]}, fail_states=True))
    h.test_result("doctor: a failed state lookup is reported",
                  any("could not check requirement states: states down" in line for line in lines), repr(lines))


class LinksRaise(DoctorProvider):
    """blocked_by raises for every issue, so no link is read."""

    def blocked_by(self, number):
        raise provider.ProviderError("links down")


def doctor_unread_cases():
    path = tickets.registry_path("o.corrupt")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    repoconfig.repo_name = lambda root: "o.corrupt"
    provider.for_repo = lambda root, cfg: DoctorProvider({})
    lines = repoconfig._deps_lines(TMP, repoconfig.parse(BASE))
    h.test_result("doctor: a corrupt tickets.json gives a WARN deps line",
                  any(line.startswith("WARN deps: could not check requirements:") for line in lines), repr(lines))
    row = {"issue": 3, "requires": [8]}
    lines = doctor("o.unread", [row], LinksRaise({}))
    warn = "WARN deps: could not read every dependency source for #3; disagreements there may be missed"
    h.test_result("doctor: a failed blocked_by read gives exactly one line naming the ticket",
                  lines.count(warn) == 1 and len([x for x in lines if "could not read" in x]) == 1, repr(lines))


def filing_cases():
    from scripts.flow3.steps import common
    one = common.filing_options(12)
    many = common.filing_options(12, count=2)
    want_one = ("Files an issue and queues it behind this ticket: it stays blocked until #12's work is merged "
                "(closing it unmerged is not enough unless `deps.strict_closed: false`).")
    want_many = ("Files issues and queues them behind this ticket: they stay blocked until #12's work is merged "
                 "(closing it unmerged is not enough unless `deps.strict_closed: false`).")
    got_one = [o["consequence"] for o in one if o["id"] == common.FILE_BLOCKED_OPTION]
    got_many = [o["consequence"] for o in many if o["id"] == common.FILE_BLOCKED_OPTION]
    h.test_result("filing: file_blocked consequence for one issue", got_one == [want_one], repr(got_one))
    h.test_result("filing: file_blocked consequence for several issues", got_many == [want_many], repr(got_many))


for case in (t15, doctor_cases, doctor_unread_cases, filing_cases):
    try:
        case()
    except Exception as exc:  # noqa: BLE001
        h.test_result(case.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
