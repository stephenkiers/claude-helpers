"""
testctl: test-suite control tools. Stdlib only.

`python3 -m scripts.testctl guard --base <rev>` counts what a ticket adds to the test suite (new test units by
size class, added test lines, misplaced test files, doc-only checks, patch-heavy units) and compares each count
with a cap. Only units that are new since the base count, so existing tests never trip a cap.

`python3 -m scripts.testctl mutation` (`just mutation-run`) is the periodic, read-only mutation run: it finds
pseudo-tested functions (body replaced by a default return, no owner suite fails) and surviving mutants in a
scoped slice, and keeps a kill matrix per run under ~/.claude/testctl/mutation/<owner>.<name>/. It reports; it never
edits or deletes a test.
"""
