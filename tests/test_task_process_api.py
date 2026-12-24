# -*- coding: utf-8 -*-
"""Тесты публичного процессного API модульных задач."""

import threading
import unittest

from tests.support import SRC  # noqa: F401
from tests.qt_support import qapp

from PyQt5.QtCore import QEventLoop, QTimer

from app.processes import ProcessCancelled, ProcessExecutor
from sdk.kernel.api import TaskApi, TaskCancelled
from ui.platform.sdk_bridge.tasks import TaskApiAdapter
from ui.platform.tasks import TaskService


def _sum_worker(left, right):
    return left + right


class _RecordingExecutor:
    def __init__(self, cancel=False):
        self.cancel = cancel
        self.calls = []

    def workers(self):
        return 1

    def can_spawn_processes(self):
        return False

    def map(
        self,
        worker,
        jobs,
        *,
        progress=None,
        should_stop=None,
        chunksize=1,
        label="",
    ):
        jobs = list(jobs)
        self.calls.append(
            {
                "jobs": jobs,
                "chunksize": chunksize,
                "label": label,
                "stopped": (
                    should_stop() if should_stop is not None else None
                ),
            }
        )
        if self.cancel:
            raise ProcessCancelled("cancelled in worker")
        if progress is not None:
            total = len(jobs)
            for index in range(1, total + 1):
                progress(index, total, label)
        return [worker(job) for job in jobs]


class TaskProcessApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qapp()

    def _wait_until(self, predicate, timeout=5000):
        loop = QEventLoop()
        timer = QTimer()
        timer.setInterval(10)

        def check():
            if predicate():
                loop.quit()

        timer.timeout.connect(check)
        timer.start()
        QTimer.singleShot(timeout, loop.quit)
        loop.exec_()
        timer.stop()
        return predicate()

    def test_run_process_returns_result_in_ui_thread(self):
        service = TaskService(max_workers=2)
        executor = ProcessExecutor(workers=2)
        self.addCleanup(executor.shutdown)
        self.addCleanup(service.shutdown, 1000)
        adapter = TaskApiAdapter(service, process_executor=executor)
        adapter.bind_owner("demo")
        done = []
        callback_threads = []

        handle = adapter.run_process(
            _sum_worker,
            2,
            3,
            operation_key="demo.process",
            title="Demo process",
            on_done=lambda result, error: (
                callback_threads.append(threading.current_thread()),
                done.append((result, error)),
            ),
        )

        self.assertTrue(self._wait_until(lambda: done))
        self.assertEqual(done, [(5, None)])
        self.assertEqual(handle.owner, "demo")
        self.assertTrue(handle.key.endswith("demo.process"))
        self.assertTrue(
            all(
                thread is threading.main_thread()
                for thread in callback_threads
            )
        )

    def test_run_process_without_executor_is_rejected(self):
        service = TaskService(max_workers=1)
        self.addCleanup(service.shutdown, 1000)
        adapter = TaskApiAdapter(service)

        with self.assertRaises(RuntimeError):
            adapter.run_process(
                _sum_worker,
                1,
                2,
                operation_key="demo.no-process",
                title="No process",
            )

    def test_run_process_reports_progress_and_owner_through_shared_runner(self):
        service = TaskService(max_workers=1)
        executor = _RecordingExecutor()
        self.addCleanup(service.shutdown, 1000)
        adapter = TaskApiAdapter(service, process_executor=executor)
        adapter.bind_owner("demo")
        done = []

        handle = adapter.run_process(
            _sum_worker,
            2,
            3,
            operation_key="demo.shared",
            title="Shared process",
            on_done=lambda result, error: done.append((result, error)),
        )

        self.assertTrue(self._wait_until(lambda: done))
        self.assertEqual(done, [(5, None)])
        self.assertEqual(handle.owner, "demo")
        self.assertEqual(len(executor.calls), 1)
        call = executor.calls[0]
        self.assertEqual(len(call["jobs"]), 1)
        self.assertEqual(call["chunksize"], 1)
        self.assertEqual(call["label"], "Shared process")
        self.assertFalse(call["stopped"])
        self.assertEqual((handle.done, handle.total), (1, 1))

    def test_run_process_cancel_is_sdk_task_cancelled(self):
        service = TaskService(max_workers=1)
        executor = _RecordingExecutor(cancel=True)
        self.addCleanup(service.shutdown, 1000)
        adapter = TaskApiAdapter(service, process_executor=executor)
        adapter.bind_owner("demo")
        done = []

        adapter.run_process(
            _sum_worker,
            1,
            2,
            title="Cancel process",
            on_done=lambda result, error: done.append((result, error)),
        )

        self.assertTrue(self._wait_until(lambda: done))
        self.assertEqual(done[0][0], None)
        self.assertIsInstance(done[0][1], TaskCancelled)

    def test_process_map_uses_enclosing_task_title_chunksize_and_progress(self):
        service = TaskService(max_workers=1)
        executor = _RecordingExecutor()
        self.addCleanup(service.shutdown, 1000)
        adapter = TaskApiAdapter(service, process_executor=executor)
        adapter.bind_owner("demo")
        progress = []
        done = []

        def work(_log):
            return adapter.process_map(
                _sum_worker,
                [(1, 2), (3, 4)],
                chunksize=4,
                progress=lambda d, t, m: progress.append((d, t, m)),
            )

        handle = adapter.run(
            work,
            operation_key="demo.map",
            title="Map title",
            on_done=lambda result, error: done.append((result, error)),
        )

        self.assertTrue(self._wait_until(lambda: done))
        self.assertEqual(done, [((3, 7), None)])
        self.assertEqual(handle.owner, "demo")
        self.assertEqual(len(executor.calls), 1)
        call = executor.calls[0]
        self.assertEqual(call["chunksize"], 4)
        self.assertEqual(call["label"], "Map title")
        self.assertFalse(call["stopped"])
        self.assertEqual(
            progress,
            [(1, 2, "Map title"), (2, 2, "Map title")],
        )
        self.assertEqual((handle.done, handle.total), (2, 2))

    def test_process_map_cancel_translates_through_shared_runner(self):
        adapter = TaskApiAdapter(
            object(),
            process_executor=_RecordingExecutor(cancel=True),
        )

        with self.assertRaises(TaskCancelled):
            adapter.process_map(_sum_worker, [(1, 2)])

    def test_run_process_and_process_map_share_process_runner(self):
        service = TaskService(max_workers=1)
        executor = _RecordingExecutor()
        self.addCleanup(service.shutdown, 1000)
        adapter = TaskApiAdapter(service, process_executor=executor)
        calls = []
        original = adapter._run_process_jobs

        def spy(*args, **kwargs):
            calls.append(kwargs.get("label"))
            return original(*args, **kwargs)

        adapter._run_process_jobs = spy

        run_done = []
        adapter.run_process(
            _sum_worker,
            1,
            2,
            title="Single",
            on_done=lambda result, error: run_done.append((result, error)),
        )
        self.assertTrue(self._wait_until(lambda: run_done))
        self.assertEqual(run_done, [(3, None)])

        map_done = []

        def work(_log):
            return adapter.process_map(_sum_worker, [(2, 3)])
        adapter.run(
            work,
            title="Map",
            on_done=lambda result, error: map_done.append((result, error)),
        )
        self.assertTrue(self._wait_until(lambda: map_done))
        self.assertEqual(map_done, [((5,), None)])
        self.assertEqual(calls, ["Single", "Map"])
        self.assertEqual(len(executor.calls), 2)

    def test_task_api_exposes_run_process(self):
        self.assertTrue(hasattr(TaskApi, "run_process"))
