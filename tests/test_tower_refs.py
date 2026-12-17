#!/usr/bin/env python3
"""Card references are checked with gh before they become links."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _test_harness  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.tower import refs  # noqa: E402


def _proc(code: int, out: str = "", err: str = "") -> "subprocess.CompletedProcess[str]":
    return subprocess.CompletedProcess([], code, out, err)


class RefsTest(unittest.TestCase):
    def setUp(self) -> None:
        refs._CACHE.clear()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "acme.widgets.flow.yaml").write_text("provider: github\n")
        (self.home / "other.gears.flow.yaml").write_text("provider: github\n")

    def test_target_repo(self) -> None:
        for target, want in (("", ("acme", "widgets")), ("gears", ("other", "gears")),
                             ("cogs", ("acme", "cogs")), ("x/y", ("x", "y")), ("x/..", None)):
            self.assertEqual(refs.target_repo("widgets", target, self.home), want, target)

    def test_pull_request_is_found_once_and_cached(self) -> None:
        out = '{"state": "open", "title": "T", "pull_request": {}}'
        with mock.patch.object(refs.subprocess, "run", return_value=_proc(0, out)) as run:
            for _ in range(2):
                self.assertEqual(refs.lookup("widgets", "", 7, self.home),
                                 {"url": "https://github.com/acme/widgets/pull/7", "open": True, "title": "T"})
        self.assertEqual(run.call_count, 1)

    def test_missing_number_is_cached_but_a_failure_is_not(self) -> None:
        for err, calls in (("gh: Not Found (HTTP 404)", 1), ("could not connect", 2)):
            refs._CACHE.clear()
            with mock.patch.object(refs.subprocess, "run", return_value=_proc(1, err=err)) as run:
                self.assertIsNone(refs.lookup("widgets", "", 8, self.home))
                self.assertIsNone(refs.lookup("widgets", "", 8, self.home))
            self.assertEqual(run.call_count, calls, err)


if __name__ == "__main__":
    unittest.main()
