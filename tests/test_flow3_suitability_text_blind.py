#!/usr/bin/env python3
"""Behaviour tests for the text helpers in scripts/flow3/suitability.py: cleaning, hashing, copy prompt."""

import _test_harness  # noqa: F401  (isolates direct runs)

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import comments, suitability  # noqa: E402
from scripts.flow3.provider import Issue, IssueComment  # noqa: E402

h = Harness("flow3 suitability text")

# clean_text: one line, no ANSI or control characters, capped length
for name, given, words in [
    ("newlines collapse", "one\r\ntwo\n\nthree\rfour", ["one", "two", "three", "four"]),
    ("tabs and runs of spaces collapse", "one\t\ttwo    three", ["one", "two", "three"]),
    ("ANSI colour is stripped", "\x1b[31mred\x1b[0m text", ["red", "text"]),
    ("ANSI title sequence is stripped", "\x1b]0;title\x07after", ["after"]),
    ("control characters are stripped", "one\x00 two\x07 three\x7f \x08four", ["one", "two", "three", "four"]),
]:
    got = suitability.clean_text(given, 200)
    ok = got.split() == words and got.isprintable()
    h.test_result("clean_text: " + name, ok, "got %r" % got)

got = suitability.clean_text("x" * 500, 160)
h.test_result("clean_text: caps length", 0 < len(got) <= 160, "got %d characters" % len(got))
got = suitability.clean_text("short", 160)
h.test_result("clean_text: leaves short text alone", got == "short", "got %r" % got)

# copy_prompt: the investigation command, a fixed prompt otherwise
got = suitability.copy_prompt("investigation", "octo/widgets", 42)
h.test_result("copy_prompt: investigation", got == "/expert-spike octo/widgets#42", "got %r" % got)

REASON = "It asks why the nightly job is slow."
for kind in ("experiment", "human_action", None):  # None: declined
    suitability.derive({"ticket_kind": kind or "investigation", "reason": REASON, "steps": []})
    got = suitability.copy_prompt(kind, "octo/widgets", 42)
    ok = (bool(got.strip()) and got == suitability.copy_prompt(kind, "octo/widgets", 42)
          and "/expert-spike" not in got and REASON not in got)
    h.test_result("copy_prompt: fixed prompt for %s" % (kind or "declined"), ok, "got %r" % got)

want = {"experiment": "an experiment", "investigation": "an investigation", "human_action": "a human action"}
h.test_result("LOOKS_LIKE wording", suitability.LOOKS_LIKE == want, "got %r" % suitability.LOOKS_LIKE)

# text_sha: line endings and trailing whitespace do not count, everything else does
TEXT = "Title\n\nThe body.\n\n> a member comment\n\n> an outsider comment"
base = suitability.text_sha(TEXT)
h.test_result("text_sha: sha256 hex", base == hashlib.sha256(TEXT.encode()).hexdigest(), "got %r" % base)
for name, changed in [
    ("CRLF", TEXT.replace("\n", "\r\n")),
    ("trailing spaces and tabs", TEXT.replace("\n", "  \t\n") + "   "),
]:
    h.test_result("text_sha: unchanged by " + name, suitability.text_sha(changed) == base)
for name, changed in [
    ("title", TEXT.replace("Title", "Other title")),
    ("body", TEXT.replace("The body.", "The new body.")),
    ("member comment", TEXT.replace("a member comment", "an edited member comment")),
    ("outsider comment", TEXT.replace("an outsider comment", "an edited outsider comment")),
    ("added comment", TEXT + "\n\n> one more"),
    ("leading whitespace", TEXT.replace("The body.", "  The body.")),
]:
    h.test_result("text_sha: changes with the " + name, suitability.text_sha(changed) != base)


# ticket_text: what gets fingerprinted and judged
def comment(body: str, association: str = "owner") -> IssueComment:
    return IssueComment(author="alice", association=association, created="2026-01-01", body=body)


def issue(title: str = "Title", body: str = "The body.", said: tuple = ()) -> Issue:
    return Issue(number=42, title=title, body=body, state="open", depends_on=(), comments=said)


MEMBER, OUTSIDER = comment("a member comment"), comment("an outsider comment", "none")
ticket = issue(said=(MEMBER, OUTSIDER, comment("an org comment", "member")))
for trust in (False, True):
    want_text = "Title\n\nThe body.\n\n" + comments.comments_text(ticket.comments, trust, tag="ticket")
    got_pair = suitability.ticket_text(ticket, trust)
    h.test_result("ticket_text: layout, trust_org_members=%s" % trust, got_pair == (want_text, False),
                  "got %r" % (got_pair,))


def sha(changed: Issue) -> str:
    return suitability.text_sha(suitability.ticket_text(changed)[0])


#  the judged text leaves out the Human steps section
STEPS_BODY = "The body.\n\n## Human steps\n\n- [ ] Rotate the key\n"
judged = suitability.ticket_text(issue(body=STEPS_BODY))[0]
h.test_result("ticket_text: leaves out the Human steps section",
              "Rotate the key" not in judged and "Human steps" not in judged and judged.startswith("Title\n\nThe body."),
              "got %r" % judged)

base = sha(issue(said=(MEMBER, OUTSIDER)))
for name, changed_issue in [
    ("title", issue(title="Other title", said=(MEMBER, OUTSIDER))),
    ("body", issue(body="The new body.", said=(MEMBER, OUTSIDER))),
    ("member comment", issue(said=(comment("edited"), OUTSIDER))),
    ("outsider comment", issue(said=(MEMBER, comment("edited", "none")))),
    ("added comment", issue(said=(MEMBER, OUTSIDER, comment("one more", "none")))),
]:
    h.test_result("ticket fingerprint: changes with the " + name, sha(changed_issue) != base)

for name, changed_issue, truncated in [
    ("too many member comments", issue(said=(MEMBER,) * (comments.MAX_COMMENTS + 1)), True),
    ("too many outsider comments", issue(said=(OUTSIDER,) * (comments.MAX_COMMENTS + 1)), True),
    ("a comment over the limit", issue(said=(comment("x" * (comments.MAX_COMMENT_CHARS + 1)),)), True),
    ("a comment at the limit", issue(said=(comment("x" * comments.MAX_COMMENT_CHARS),)), False),
    ("long title and body", issue(title="t" * 40000, body="b" * 40000), False),
]:
    got_flag = suitability.ticket_text(changed_issue)[1]
    h.test_result("ticket_text: truncated for " + name, got_flag is truncated, "got %r" % got_flag)

h.summarize_and_exit()
