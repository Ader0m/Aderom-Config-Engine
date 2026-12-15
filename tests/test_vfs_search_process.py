# -*- coding: utf-8 -*-
"""Процессный поиск по VFS."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from app.processes import ProcessCancelled, ProcessExecutor
from app.search import VfsSearchService


class VfsSearchServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "configs"
        self.root.mkdir()
        self.executor = ProcessExecutor(workers=2)
        self.addCleanup(self.executor.shutdown)
        self.service = VfsSearchService(self.executor)
        self.forest = SimpleNamespace(scan_dir=self.root)

    def _write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_finds_matches_and_preserves_snapshot_metadata(self):
        first = self._write("a.ltx", "needle\nneedle\n")
        self._write("sub/b.xml", "<root>needle</root>\n")
        calls = []

        result = self.service.search_text(
            self.forest,
            "needle",
            source_files={first: "draft needle\n"},
            progress=lambda done, total, message: calls.append(
                (done, total, message)
            ),
            snapshot_id="snap-1",
            overlay_revision="overlay-1",
        )

        self.assertEqual(result.files_matched, 2)
        self.assertEqual(result.total_matches, 2)
        self.assertEqual(result.snapshot_id, "snap-1")
        self.assertEqual(result.overlay_revision, "overlay-1")
        self.assertEqual(calls[-1][0], calls[-1][1])
        by_name = {
            match.relative_path.replace("\\", "/"): match
            for match in result.matches
        }
        self.assertEqual(by_name["a.ltx"].first_line, 1)

    def test_max_files_limits_shown_results(self):
        for index in range(5):
            self._write("f%d.ltx" % index, "needle\n")

        result = self.service.search_text(
            self.forest,
            "needle",
            max_files=2,
        )

        self.assertEqual(len(result.matches), 2)
        self.assertEqual(result.files_matched, 5)
        self.assertTrue(result.truncated)

    def test_cancellation_propagates(self):
        self._write("a.ltx", "needle\n")

        with self.assertRaises(ProcessCancelled):
            self.service.search_text(
                self.forest,
                "needle",
                should_stop=lambda: True,
            )
