"""
testctl: test-suite control tools. Stdlib only.

`python3 -m scripts.testctl guard --base <rev>` counts what a ticket adds to the test suite (new test units by
size class, added test lines, misplaced test files, doc-only checks, patch-heavy units) and compares each count
with a cap. Only units that are new since the base count, so existing tests never trip a cap.
"""
