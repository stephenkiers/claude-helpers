#!/usr/bin/env python3
"""Tests for scripts/flow3/human_steps.py: the errands a person does for a ticket."""

import _test_harness  # noqa: F401  (isolates direct runs)

import itertools
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-human-steps-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import human_steps as hs, state  # noqa: E402
from scripts.flow3.provider import Issue  # noqa: E402

h = Harness("flow3 human steps")
_issues = itertools.count(1)
NOW = "2026-12-26T10:00:00+00:00"
BEFORE, MERGE = "Create the cloud project", "Turn on billing"
BODY = ("Wire up payments for the app.\n\n## Human steps\n- [ ] %s\n  Bring back: the project ID\n"
        "- [ ] %s (before merge)\n" % (BEFORE, MERGE))


def check(name, cond, detail=""):
    h.test_result(name, bool(cond), str(detail))


def refused(fn):
    """The StepError message fn raises, or None when it does not raise."""
    try:
        fn()
    except hs.StepError as exc:
        return str(exc) or "refused"
    return None


def issue_of(body):
    return Issue(number=1, title="Payments ticket", body=body, state="open", depends_on=())


def new_flow(body=BODY):
    """A fresh flow with the body's steps synced; returns (flow, issue number, step ids in order)."""
    number = next(_issues)
    flow = state.FlowDir.create("repo-h", number, "Payments ticket", Path(_TMP) / "repo-h")
    book = hs.sync(flow, issue_of(body)) if body else hs.load(flow)
    return flow, number, [s.id for s in book.steps]


def answer_panel(flow, build, sha="sha-1"):
    hs.propose(flow, [], preselect_build=False, text_sha=sha)
    return hs.confirm(flow, [], build)


def t1_parse():
    body = ("```\n## Human steps\n- [ ] Fenced fake\n```\n\n## Human steps\n- [ ] First\n  Bring back: the ID\n"
            "- [ ] Second (before merge)\n- [x] Third (before the merge)\n")
    steps, _notes = hs.parse(body)
    check("T1 order, fenced heading ignored", [s.text.split()[0] for s in steps] == ["First", "Second", "Third"], steps)
    check("T1 timing", [s.when for s in steps] == ["before_build", "before_merge", "before_merge"], steps)
    check("T1 bring back", [s.asks for s in steps] == ["the ID", None, None], steps)
    check("T1 ticked stays open", steps[2].status == "open" and steps[2].ticked_in_issue
          and not steps[0].ticked_in_issue and all(s.source == "issue" for s in steps), steps)
    check("T1 only fenced gives nothing", hs.parse("```\n## Human steps\n- [ ] x\n```\n")[0] == ())
    for name, line in (("line", "this is not a step"), ("marker", "- [ ] Call them (before lunch)")):
        check("T1 unreadable %s noted" % name, hs.parse("## Human steps\n- [ ] ok\n%s\n" % line)[1])


def t2_merge_and_sync():
    old, _ = hs.parse("## Human steps\n- [ ] a\n- [ ] b\n- [ ] c\n")
    old = hs.mark_done(old, old[0].id, "res-a", now=NOW)
    old = hs.mark_dropped(old, old[1].id, "not needed", now=NOW)
    new, _ = hs.parse("## Human steps\n- [ ] d\n")
    got = {s.text: s for s in hs.merge_parsed(old, new)}
    check("T2 adds and keeps", sorted(got) == ["a", "b", "c", "d"], got)
    check("T2 done and dropped kept", (got["a"].status, got["a"].result, got["b"].status, got["b"].reason)
          == ("done", "res-a", "dropped", "not needed"), got)
    check("T2 removed open step", got["c"].status == "open" and not got["c"].in_issue and got["d"].in_issue, got)
    flow, _, _ = new_flow()
    before = hs.load(flow)
    for label, issue in (("None", None), ("empty body", issue_of(""))):
        hs.sync(flow, issue)
        check("T2 sync %s changes nothing" % label, hs.load(flow) == before)


def t3_t4_marking_and_secrets():
    steps = (hs.Step(id="s1", text="Make it", asks="the ID", when="before_build", source="issue"),)
    for label, sid, result in (("unknown id", "nope", "x"), ("no result", "s1", None), ("blank result", "s1", ""),
                               ("oversize", "s1", "word " * 400000)):
        check("T3 refuses " + label, refused(lambda: hs.mark_done(steps, sid, result, now=NOW)))
    done = hs.mark_done(steps, "s1", "first", now=NOW)
    # Contract change (#1292 review ruling): a repeated done is refused, not silently ignored.
    check("T3 repeat is refused, keeping the first result",
          refused(lambda: hs.mark_done(done, "s1", "second", now=NOW)) == hs.ALREADY_DONE and done[0].result == "first")

    secrets = ["-----BEGIN RSA " + "PRIVATE KEY-----", "ghp_" + "a1B2" * 9,
               "github_" + "pat_" + "a1B2" * 6 + "_" + "c3D4" * 14, "sk-" + "a1B2" * 12,
               "AKIA" + "ABCDEFGHIJKLMNOP"]
    for value in secrets:
        for text in (value, "the value is %s thanks" % value):
            name = hs.secret_shape(text)
            check("T4 recognises " + value[:6], name and value not in name, name)
        message = refused(lambda: hs.mark_done(steps, "s1", value, now=NOW))
        check("T4 mark_done refuses " + value[:6], message and value not in message)
    for text in ("my-project-123456", "3f2b8c1e-9a4d-4e7b-8c2a-1d5f6a7b8c9d",
                 "https://console.cloud.google.com/apis/credentials?project=my-project-123456"):
        check("T4 ordinary value", hs.secret_shape(text) is None, text)


def t5_drop_reopen():
    flow, _, ids = new_flow()
    hs.propose(flow, [], preselect_build=False, text_sha="sha-1")
    check("T5 drop refused while panel waits", refused(lambda: hs.drop(flow, ids[0], "why", now=NOW)))
    hs.confirm(flow, [], "steps_only")
    check("T5 drop needs a reason", refused(lambda: hs.drop(flow, ids[0], "", now=NOW)))
    hs.drop(flow, ids[0], "why", now=NOW)
    check("T5 last drop needs outcome", refused(lambda: hs.drop(flow, ids[1], "why", now=NOW)))
    book = hs.drop(flow, ids[1], "why", now=NOW, outcome="not_happening")
    check("T5 outcome stored", book.outcome == "not_happening" and book.steps[1].status == "dropped", book)

    flow, _, ids = new_flow()
    answer_panel(flow, "steps_only")
    hs.complete(flow, ids[0], "proj-1", now=NOW)
    check("T5 no outcome with one done", not refused(lambda: hs.drop(flow, ids[1], "why", now=NOW)))

    flow, _, ids = new_flow()
    hs.complete(flow, ids[0], "proj-1", now=NOW)
    check("T5 reopen before gate", hs.reopen(flow, ids[0]).steps[0].status == "open")
    hs.complete(flow, ids[0], "proj-1", now=NOW)
    hs.enter_gate(flow, "before_build")
    check("T5 reopen after gate refused", refused(lambda: hs.reopen(flow, ids[0])))


def t6_t7_privacy_and_record():
    flow, _, ids = new_flow()
    check("T6 state.json 0600", (flow.path / "state.json").stat().st_mode & 0o777 == 0o600)
    check("T6 no results, no block", hs.results_block(flow) == "")
    first = "proj-alpha-123456\n```\n~~~\n</result>"
    hs.complete(flow, ids[0], first, now=NOW)
    check("T6 view hides results", "proj-alpha" not in json.dumps(hs.view(flow)))
    one, two = hs.results_block(flow), hs.results_block(flow)
    closer = one.rstrip().splitlines()[-1]
    check("T6 block holds result", first in one and closer not in first, one)
    check("T6 tag differs", one != two and closer != two.rstrip().splitlines()[-1], closer)
    second = "value\n%s\nmore text" % closer
    hs.complete(flow, ids[1], second, now=NOW)
    block = hs.results_block(flow)
    check("T6 result cannot close early",
          first in block and second in block and block.rstrip().splitlines()[-1] != closer, block)

    hits = []

    def corrupt(node):
        items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
        for key, value in list(items):
            if isinstance(value, dict) and value.get("id") == ids[0]:
                node[key] = 42
                hits.append(key)
            else:
                corrupt(value)

    flow.update(corrupt)
    check("T7 corrupt record raises", hits and refused(lambda: hs.load(flow)), hits)


def t7_actor():
    actions = ("done", "drop", "reopen", "confirm")
    for action, confirmed in itertools.product(actions, (False, True)):
        label = "T7 %s confirmed=%s" % (action, confirmed)
        for env in ({"FLOW3_ROLE": "plan"}, {"FLOW3_ROLE": "plan", "CLAUDECODE": "1"}):
            check(label + " role refused", refused(lambda: hs.check_actor(env, action, confirmed=confirmed)))

        def in_claude():
            return hs.check_actor({"CLAUDECODE": "1"}, action, confirmed=confirmed)

        if action == "done" and confirmed:
            check(label + " claude session", in_claude() == "claude_session")
        else:
            check(label + " claude refused", refused(in_claude))
        check(label + " person", hs.check_actor({}, action, confirmed=confirmed) == "person")


def t8_prompt():
    flow, number, ids = new_flow()
    text = hs.claude_prompt(flow, ids[0])
    for part in (BEFORE, "the project ID", "Wire up payments for the app."):
        check("T8 contains " + part, part in text, text)
    command = "step done %d %s --confirmed" % (number, ids[0])
    ending = re.search(r"python3 -m scripts\.flow3 " + re.escape(command)
                       + r" <<'(RESULT_[0-9a-f]{16})'\n<the result the user brought back>\n(RESULT_[0-9a-f]{16})\Z", text)
    check("T8 ends with command, quoted delimiter, same opening and closing words",
          ending is not None and ending.group(1) == ending.group(2), text[-200:])
    fence = re.search(r"<step-([0-9a-f]{16})>(.*?)</step-\1>", text, re.S)
    check("T8 step and bring-back text sit inside the step fence",
          fence is not None and BEFORE in fence.group(2) and "the project ID" in fence.group(2), text)
    yes = [m.start() for m in re.finditer(r"\byes\b", text, re.IGNORECASE)]
    check("T8 asks for yes before command", yes and yes[0] < text.rfind("step done"), text)


def t9_t10_panel():
    found = [{"do": "Register the domain", "bring_back": "the domain", "when": "before_build"},
             {"do": "Sign the form", "bring_back": "", "when": "before_merge"}]
    flow, _, _ = new_flow(body="")
    check("T9 confirm without panel", refused(lambda: hs.confirm(flow, [], "build")))
    book = hs.propose(flow, found, preselect_build=False, text_sha="sha-1")
    hs.enter_gate(flow, "before_build")
    check("T9 found not yet steps", book.steps == () and hs.load(flow).steps == () and not hs.ready(flow)
          and not book.steps_only, book)
    keep, gone = [f["id"] for f in book.proposal["found"]]
    book = hs.confirm(flow, [keep], "steps_only")
    check("T9 keeps chosen", [(s.id, s.source) for s in book.steps] == [(keep, "check")]
          and book.steps_only and gone in book.removed, book)
    check("T10 stored", (book.build, book.asked_sha, book.proposal) == ("steps_only", "sha-1", None), book)
    book = hs.propose(flow, found, preselect_build=False, text_sha="sha-1")
    check("T10 same text keeps answer", book.proposal is None and book.build == "steps_only", book)
    extra = found + [{"do": "Order the card", "bring_back": "", "when": "before_build"}]
    book = hs.propose(flow, extra, preselect_build=False, text_sha="sha-2")
    ids = [f["id"] for f in (book.proposal or {}).get("found", [])]
    check("T10 new text asks again", book.build is None and book.asked_sha == "sha-2" and len(ids) == 1
          and keep not in ids and gone not in ids, book)

    for build in ("build", "dont_build"):
        flow, _, _ = new_flow(body="")
        book = answer_panel(flow, build)
        check("T9 %s is not steps_only" % build, not book.steps_only)
        book = hs.propose(flow, [], preselect_build=False, text_sha="sha-1")
        check("T10 nothing found, %s kept" % build, book.proposal is None and book.build == build, book)


def t11_gates():
    flow, _, ids = new_flow()
    answer_panel(flow, "steps_only")
    hs.complete(flow, ids[0], "proj-1", now=NOW)
    pure = hs.blocking(hs.load(flow).steps, "before_build", steps_only=True)
    entered = hs.enter_gate(flow, "before_build")
    check("T11 steps-only blocks on merge step", [s.id for s in pure] == [ids[1]]
          and [s.id for s in entered] == [ids[1]] and not hs.ready(flow), entered)
    hs.complete(flow, ids[1], None, now=NOW)
    check("T11 ready once done", hs.ready(flow))

    flow, _, ids = new_flow()
    answer_panel(flow, "build")
    hs.complete(flow, ids[0], "proj-1", now=NOW)
    check("T11 build ticket not blocked", hs.enter_gate(flow, "before_build") == ()
          and hs.blocking(hs.load(flow).steps, "before_build") == ())


def t12_stale():
    flow, _, ids = new_flow()
    hs.complete(flow, ids[0], "proj-1", now=NOW, head="h1")
    hs.complete(flow, ids[1], None, now=NOW, head=None)

    def stale():
        return [s["stale"] for s in hs.view(flow)["steps"]]

    check("T12 no ship head", stale() == [False, False], stale())
    flow.set_data("ship", {"head": "h2"})
    check("T12 ship head, none recorded", stale() == [False, True], stale())
    for when, head, expected in (("before_merge", "h2", False), ("before_merge", "h1", True),
                                 ("before_build", "h1", False), ("before_build", None, False)):
        step = hs.Step(id="s", text="t", asks=None, when=when, source="issue", status="done", head=head)
        check("T12 is_stale %s %s" % (when, head), hs.is_stale(step, "h2") is expected)


def t13_panel_need():
    section = "## Human steps\n- [ ] Call them\n"
    for body, expected in ((section, True),
                           ("# Title\n\n<!-- note\nmore -->\nDepends on #12\n\n" + section, True),
                           ("Build a page.\n\n" + section, False), ("## Human steps\n\n", False)):
        check("T13 checklist_only %r" % body[:30], hs.checklist_only(body) is expected)
    rows = [(v, None, 1, 0, True, True) for v in ("fit", "not_fit", "unsure", None)]
    rows += [("fit", "human_action", 1, 0, False, True), ("unsure", None, 1, 0, False, True),
             ("fit", None, 0, 1, False, True), ("fit", None, 1, 0, False, False),
             ("unsure", "human_action", 0, 0, False, False)]
    for verdict, kind, listed, found, only, expected in rows:
        got = hs.needs_panel(verdict, kind, listed=listed, found=found, checklist_only=only)
        check("T13 needs_panel %s" % ((verdict, kind, listed, found, only),), got is expected, got)


def t14_repeat_done_and_lock():
    flow, _, ids = new_flow()
    hs.complete(flow, ids[0], "first-result-111", now=NOW)
    message = refused(lambda: hs.complete(flow, ids[0], "second-result-222", now=NOW))
    check("T14 a repeated done is refused with the reopen hint", message == hs.ALREADY_DONE and "reopen" in message, message)
    check("T14 the first result is kept", hs.load(flow).steps[0].result == "first-result-111")
    hs.reopen(flow, ids[0])
    check("T14 reopen then done replaces it",
          hs.complete(flow, ids[0], "second-result-222", now=NOW).steps[0].result == "second-result-222")
    check("T14 can_complete answers before a result is read",
          refused(lambda: hs.check_can_complete(hs.load(flow), ids[0])) == hs.ALREADY_DONE)

    flow, _, ids = new_flow()
    hs.enter_gate(flow, "before_build")
    book = hs.load(flow)
    check("T14 locked_until_build: a before-merge step while parked before the build",
          hs.locked_until_build(book, book.steps[1]) and not hs.locked_until_build(book, book.steps[0]))
    message = refused(lambda: hs.complete(flow, ids[1], None, now=NOW))
    check("T14 a before-merge step can't be done before the build", message == hs.LOCKED_MESSAGE, message)
    check("T14 nothing was written", hs.load(flow).steps[1].status == "open")
    check("T14 the before-build step can be done", hs.complete(flow, ids[0], "proj-alpha-123456", now=NOW))
    hs.drop(flow, ids[1], "not needed", now=NOW)
    check("T14 a locked step can still be dropped, and reopened", hs.reopen(flow, ids[1]).steps[1].status == "open")
    hs.leave_gate(flow, "before_build")
    hs.enter_gate(flow, "before_merge")
    check("T14 unlocked at the merge gate", hs.complete(flow, ids[1], None, now=NOW).steps[1].status == "done")

    flow, _, ids = new_flow()
    answer_panel(flow, "steps_only")
    hs.enter_gate(flow, "before_build")
    check("T14 a steps-only ticket never locks", hs.complete(flow, ids[1], None, now=NOW).steps[1].status == "done")


def t15_parse_forms():
    body = ("## Human steps\n* [ ] Star bullet\n+ [ ] Plus bullet\n1. [ ] Numbered\n2) [ ] Paren\n"
            "    - [ ] Deep indent (before the merge).\n- [ ] Comma (before merge),\n")
    steps, notes = hs.parse(body)
    check("T15 every bullet form is a step", [s.text for s in steps] ==
          ["Star bullet", "Plus bullet", "Numbered", "Paren", "Deep indent", "Comma"], (steps, notes))
    check("T15 trailing punctuation after the timing", [s.when for s in steps][4:] == ["before_merge"] * 2, steps)
    check("T15 no note for them", not notes, notes)
    check("T15 prose is still noted", hs.parse("## Human steps\n- [ ] ok\njust words\n")[1])


def t16_storage_and_sync():
    flow, number, ids = new_flow()
    flow.update(lambda doc: doc["data"][hs.KEY].update(future_field=7))
    flow.update(lambda doc: doc["data"][hs.KEY]["steps"][0].update(future_step_field="keep"))
    hs.complete(flow, ids[0], "proj-alpha-123456", now=NOW)
    raw = json.loads((flow.path / "state.json").read_text())["data"][hs.KEY]
    check("T16 unknown keys survive a rewrite", raw.get("future_field") == 7
          and raw["steps"][0].get("future_step_field") == "keep", raw)

    flow, number, ids = new_flow()
    base = hs.load(flow).synced_at + 1000.0
    hs.sync(flow, issue_of(BODY + "- [ ] Newer step\n"), fetched_at=base + 200.0)
    check("T16 a newer read adds the step", len(hs.load(flow).steps) == 3)
    hs.sync(flow, issue_of(BODY + "- [ ] Other step\n"), fetched_at=base + 100.0)
    book = hs.load(flow)
    check("T16 an older read arriving later changes nothing",
          len(book.steps) == 3 and book.synced_at == base + 200.0 and not any(s.text == "Other step" for s in book.steps), book)
    hs.sync(flow, issue_of(BODY + "- [ ] Newer step\n- [ ] Newest\n"), fetched_at=base + 300.0)
    check("T16 a still newer read applies", len(hs.load(flow).steps) == 4)

    long_title = "t" * 600
    cut = hs._cut(long_title, 500)
    check("T16 a cut text says so", len(cut) == 500 and cut.endswith(hs.TRUNCATED_NOTE), cut[-60:])
    check("T16 a short text is unchanged", hs._cut("short", 500) == "short")

    flow, number, ids = new_flow()
    hs.propose(flow, [{"do": "Ask them", "bring_back": None, "when": "before_build"}], preselect_build=False,
               text_sha="sha-x")
    def drop_asks(doc):
        for f in doc["data"][hs.KEY]["proposal"]["found"]:
            f.pop("asks")
    flow.update(drop_asks)
    check("T16 a proposal item with no asks key is a corrupt record", refused(lambda: hs.load(flow)))


def t17_file_mode_and_leaks():
    path = Path(_TMP) / "mode-check" / "f.txt"
    from scripts.workflow.fsutil import atomic_write_text
    atomic_write_text(path, "a")
    os.chmod(path, 0o644)
    atomic_write_text(path, "b", mode=0o600)
    check("T17 mode= sets the bits on an existing 0644 file", path.stat().st_mode & 0o777 == 0o600)
    fresh = path.with_name("new.txt")
    atomic_write_text(fresh, "c", mode=0o600)
    check("T17 mode= sets the bits on a new file", fresh.stat().st_mode & 0o777 == 0o600)
    flow, _, ids = new_flow()
    os.chmod(flow.path / "state.json", 0o644)
    hs.complete(flow, ids[0], "proj-alpha-123456", now=NOW)
    check("T17 a step write leaves state.json 0600", (flow.path / "state.json").stat().st_mode & 0o777 == 0o600)

    flow, _, ids = new_flow()
    hs.complete(flow, ids[0], "abcdefghijk", now=NOW)  # 11 characters
    check("T17 MIN_LEAK_CHARS is 12", hs.MIN_LEAK_CHARS == 12)
    check("T17 an 11-character result is not matched", hs.private_hits(flow, "it says abcdefghijk here") == ())
    hs.reopen(flow, ids[0])
    hs.complete(flow, ids[0], "abcdefghijkl", now=NOW)  # 12 characters
    check("T17 a 12-character result is matched", hs.private_hits(flow, "it says abcdefghijkl here") == (ids[0],))

    shapes = ["-----BEGIN PGP " + "PRIVATE KEY BLOCK-----", "sk_" + "live_" + "a1B2c3D4e5F6g7H8i9",
              "xoxb" + "-123456789012-abcdefABCDEF", "AIza" + "a1B2c3D4" * 4 + "xyz",
              "eyJhbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0" + "." + "abcDEF123_-xyz",
              "postgres://admin:" + "hunter2pass@db.example.com/app"]
    for value in shapes:
        name = hs.secret_shape(value)
        check("T17 recognises %s" % value[:8], name and value not in name, name)
    for text in ("https://example.com/path?x=1", "user@example.com", "postgres://db.example.com/app",
                 "sk_test_12", "The sk-ip step is done"):
        check("T17 ordinary value %r" % text[:20], hs.secret_shape(text) is None, text)


def t18_actor_and_text():
    for action in ("drop", "reopen", "confirm"):
        try:
            hs.check_actor({"CLAUDECODE": "1"}, action)
            check("T18 %s refused in a Claude session" % action, False)
        except hs.StepError as exc:
            check("T18 %s refused without a --confirmed hint" % action, "--confirmed" not in str(exc), exc)
    try:
        hs.check_actor({"CLAUDECODE": "1"}, "done")
        check("T18 done without a yes is refused", False)
    except hs.StepError as exc:
        check("T18 done without a yes says what to do", "Ask the user" in str(exc) and "--confirmed" in str(exc), exc)
    check("T18 done with a yes", hs.check_actor({"CLAUDECODE": "1"}, "done", confirmed=True) == "claude_session")
    check("T18 plain terminal", hs.check_actor({}, "drop") == "person")
    check("T18 plain strips control characters",
          hs.plain("a\x1b[31mred\x1b[0m\r\nb\tc\x9bd") == "a [31mred [0m  b c d", repr(hs.plain("a\x1b[31m\x9b")))
    flow, _, ids = new_flow()
    hs.drop(flow, ids[0], "gone", now=NOW, via="claude_session")
    check("T18 drop records who", hs.load(flow).steps[0].via == "claude_session")
    check("T18 reopen clears it", hs.reopen(flow, ids[0]).steps[0].via is None)
    only, _, _ = new_flow()
    answer_panel(only, "steps_only")
    check("T18 the scope sentences differ",
          hs.result_scope(hs.load(flow)) == hs.RESULT_SCOPE and "plan and build" in hs.RESULT_SCOPE
          and hs.result_scope(hs.load(only)) == hs.RESULT_SCOPE_STEPS_ONLY
          and "nothing will use the result" in hs.RESULT_SCOPE_STEPS_ONLY)
    from scripts.flow3 import sanitize
    from scripts.flow3.steps import common
    sample = "Fixes #12 @someone closes #3 -- done"
    check("T18 sanitize_body is the same everywhere", common.sanitize_body(sample) == sanitize.sanitize_body(sample))


for test in (t1_parse, t2_merge_and_sync, t3_t4_marking_and_secrets, t5_drop_reopen, t6_t7_privacy_and_record,
             t7_actor, t8_prompt, t9_t10_panel, t11_gates, t12_stale, t13_panel_need, t14_repeat_done_and_lock,
             t15_parse_forms, t16_storage_and_sync, t17_file_mode_and_leaks, t18_actor_and_text):
    try:
        test()
    except Exception as exc:
        check(test.__name__ + " raised", False, repr(exc))

h.summarize_and_exit()
