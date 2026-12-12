"""
Per-ticket metrics derived from a flow's events.jsonl and state.json.

Observational only (ADR-0016): this module reads flow records and git history
to report figures. It never changes a flow's outcome, and a failure to measure
must never stop or fail ship or merge.
"""

from pathlib import Path
from typing import Any, Callable, Dict

from scripts.flow3 import gitops
from scripts.testctl.inventory import is_test_file


def numstat_counts(numstat: str, is_test: Callable[[str], bool] = is_test_file) -> Dict[str, int]:
    """Sum `git diff --numstat` output into test/code added/removed and binary file counts."""
    counts = {
        'code_added': 0,
        'code_removed': 0,
        'test_added': 0,
        'test_removed': 0,
        'binary_files': 0,
    }
    for line in numstat.splitlines():
        parts = line.split('\t')
        if len(parts) != 3:
            continue
        added, removed, path = parts
        if added == '-' or removed == '-':
            counts['binary_files'] += 1
            continue
        try:
            a = int(added)
            r = int(removed)
        except ValueError:
            continue
        if is_test(path):
            counts['test_added'] += a
            counts['test_removed'] += r
        else:
            counts['code_added'] += a
            counts['code_removed'] += r
    return counts


def changed_lines(repo: Path, base_ref: str, head: str) -> Dict[str, int]:
    """Line counts for base_ref...head. The three dots diff from the merge-base."""
    output = gitops.git(
        ['diff', '--numstat', '--no-color', '--no-renames', '%s...%s' % (base_ref, head)],
        repo,
    )
    return numstat_counts(output)


def record_changed_lines(flow: Any, repo: Path, base_ref: str, head: str, at: str) -> None:
    """Write a 'changed_lines' event for the flow. Never raises."""
    try:
        counts = changed_lines(repo, base_ref, head)
        flow.event('changed_lines', at=at, base=base_ref, head=head, **counts)
    except Exception as exc:
        try:
            flow.event(
                'changed_lines',
                at=at,
                base=base_ref,
                head=head,
                error='%s: %s' % (type(exc).__name__, exc),
            )
        except Exception:
            pass
