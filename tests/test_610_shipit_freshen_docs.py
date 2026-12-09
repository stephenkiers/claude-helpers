#!/usr/bin/env python3
"""
Doc-shape tests for the stale-base freshen step in /shipit (issue #610, spec-blind).

T23: shipit.md's freshen invocation, push form, question options and flow reason.
T24: expert-flow.md is untouched; CLAUDE.md's force-push carve-out is updated.
T26: shipit.md and shipit-reference.md both describe the stranded-lease handling.

Run with: python3 tests/test_610_shipit_freshen_docs.py
"""

import re
from _test_harness import REPO_ROOT, Harness


def read(*parts):
    """Return a repo file's text, or empty string if missing."""
    try:
        return REPO_ROOT.joinpath(*parts).read_text()
    except OSError:
        return ""


def flat(text):
    """Collapse whitespace so prose wrapping does not matter."""
    return re.sub(r"\s+", " ", text)


SHIPIT = read("commands", "shipit.md")
REFERENCE = read("prompts", "shipit-reference.md")
EXPERT_FLOW = read("commands", "expert-flow.md")
CLAUDE = read("CLAUDE.md")

PUSH_FORM = (
    "git push --force-with-lease=<branch>:<lease_sha> origin "
    "<HEAD-sha>:refs/heads/<branch>"
)
STALE_REASON = "needs human: stale pushed branch, rebase needs force-push"
LEASE_REASON = "needs human: branch rebased locally, push needs force-with-lease"

h = Harness("SHIPIT FRESHEN DOC SHAPE (ISSUE #610, SPEC-BLIND)")
t = h.test_result

# ============================================================================
print("[T23] shipit.md freshen step")
freshen_call = re.search(r"scripts\.workflow\.cli checks freshen\b[^\n]*", SHIPIT)
validate_call = re.search(r"scripts\.workflow\.cli checks validate\b", SHIPIT)
t("`checks freshen` call exists", freshen_call is not None)
t(
    "`checks freshen` call appears before the `checks validate` call",
    freshen_call is not None and validate_call is not None
    and freshen_call.start() < validate_call.start(),
)
t(
    'freshen call passes "${FRESHEN_ARGS[@]}"',
    freshen_call is not None and '"${FRESHEN_ARGS[@]}"' in freshen_call.group(0),
)
t("FRESHEN_ARGS is initialised as an array", "FRESHEN_ARGS=()" in SHIPIT)
t("FRESHEN_ARGS is appended with +=(", "FRESHEN_ARGS+=(" in SHIPIT)
t(
    "no unquoted $FRESHEN_ARGS",
    re.search(r'(?<!")\$(?:FRESHEN_ARGS\b|\{FRESHEN_ARGS\b)', SHIPIT) is None,
)
t("exact force-with-lease push form is present", PUSH_FORM in SHIPIT)
for label in ("Rebase + force-with-lease", "Ship on stale base (today)"):
    t(f"interactive option '{label}' is present", label in SHIPIT)
t(
    "third interactive option 'Stop' is listed with the other two",
    re.search(r"Ship on stale base \(today\).{0,200}?\bStop\b", flat(SHIPIT)) is not None,
)
t("flow FAILED reason for a stale pushed branch", STALE_REASON in flat(SHIPIT))
t("--rebase-pushed is documented", "--rebase-pushed" in SHIPIT)
t(
    "no bare --force or -f push",
    re.search(r"git push\b[^\n`#]*\s(?:--force|-f)(?![-\w=])", SHIPIT) is None,
)

# ============================================================================
print("[T24] expert-flow.md untouched; CLAUDE.md carve-out updated")
t("commands/expert-flow.md is readable", bool(EXPERT_FLOW))
t("expert-flow.md does not mention `checks freshen`", "checks freshen" not in EXPERT_FLOW)
section = re.search(r"^## Force-push carve-out\n(.*?)(?=^## |\Z)", CLAUDE, re.M | re.S)
carve_out = section.group(1) if section else ""
t("carve-out still says four commands", "Four commands are authorized" in flat(carve_out))
t("carve-out mentions --rebase-pushed", "--rebase-pushed" in carve_out)

# ============================================================================
print("[T26] stranded-lease handling in both docs")
for name, doc in (("shipit.md", SHIPIT), ("shipit-reference.md", REFERENCE)):
    text = flat(doc)
    paragraphs = [flat(p) for p in re.split(r"\n\s*\n", doc)]

    t(f"{name}: Lease note says the branch was rebased locally",
      "branch was rebased locally" in text)
    t(f"{name}: exact push form is present", PUSH_FORM in text)
    t(
        f"{name}: every stop after a set lease_sha reports it",
        any(
            re.search(r"\b(every|any|each)\b[^.]*\bstop", p, re.I) and "lease_sha" in p
            for p in paragraphs
        ),
    )
    t(
        f"{name}: options 'Push with force-with-lease' / 'Stop'",
        re.search(r"Push with force-with-lease\W{1,12}Stop\b", text) is not None,
    )
    t(f"{name}: flow FAILED reason for a locally rebased branch", LEASE_REASON in text)
    t(
        f"{name}: a rejected plain push stops, never retried with --force or -f",
        any(
            re.search(r"reject", p, re.I)
            and re.search(r"\bstop", p, re.I)
            and re.search(r"\bnever\b", p, re.I)
            and re.search(r"--force(?![-\w])", p)
            and re.search(r"(?<![-\w])-f(?![-\w])", p)
            for p in paragraphs
        ),
    )

print()
h.summarize_and_exit()
