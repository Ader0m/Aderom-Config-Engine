# -*- coding: utf-8 -*-
"""CPU-heavy Python уходит в ProcessExecutor, а не в поток TaskService."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import SRC  # noqa: F401

from app.projects.line_changes import changed_line_ranges_job
from app.projects.service import ProjectService
from core.resolver.service import ResolverService


class _FakeExecutor:
    def __init__(self, workers=2):
        self._workers = workers
        self.calls = []

    def workers(self):
        return self._workers

    def map(self, worker, jobs, **_kwargs):
        jobs = list(jobs)
        self.calls.append((worker, jobs))
        return [worker(job) for job in jobs]


class _NoopServices:
    pass


class UiOffloadTest(unittest.TestCase):
    def test_large_line_diff_uses_process_executor(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = _FakeExecutor()
            service = ProjectService(
                Path(directory) / "projects",
                process_executor=executor,
            )
            original = "header\n" + ("line\n" * 40000)
            current = "header\n" + ("line\n" * 20000) + "changed\n" + (
                "line\n" * 19999
            )
            with mock.patch(
                "app.projects.service.can_spawn_processes",
                return_value=True,
            ):
                ranges = service._changed_line_ranges(original, current)
            self.assertEqual(len(executor.calls), 1)
            worker, jobs = executor.calls[0]
            self.assertIs(worker, changed_line_ranges_job)
            self.assertEqual(jobs, [(original, current)])
            self.assertIsNotNone(ranges)

    def test_small_line_diff_stays_in_process(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = _FakeExecutor()
            service = ProjectService(
                Path(directory) / "projects",
                process_executor=executor,
            )
            with mock.patch(
                "app.projects.service.can_spawn_processes",
                return_value=True,
            ):
                service._changed_line_ranges("a\n", "b\n")
            self.assertEqual(executor.calls, [])

    def test_resolver_uses_process_only_for_large_roots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "system.ltx"
            root.write_text("[section]\nkey = value\n" * 20000, encoding="utf-8")
            executor = _FakeExecutor()
            service = ResolverService(process_executor=executor)
            with mock.patch(
                "core.api.parallel.can_spawn_processes",
                return_value=True,
            ):
                self.assertTrue(service._should_use_process(root))
                small = Path(directory) / "small.ltx"
                small.write_text("[section]\nkey = value\n", encoding="utf-8")
                self.assertFalse(service._should_use_process(small))


if __name__ == "__main__":
    unittest.main()
