# -*- coding: utf-8 -*-
"""Тесты публичного процессного API модульных задач."""

import threading
import unittest

from tests.support import SRC  # noqa: F401
from tests.qt_support import qapp

from PyQt5.QtCore import QEventLoop, QTimer

from app.processes import ProcessExecutor
from sdk.kernel.api import TaskApi
from ui.platform.sdk_bridge.tasks import TaskApiAdapter
from ui.platform.tasks import TaskService


def _sum_worker(left, right):
    return left + right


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

    def test_task_api_exposes_run_process(self):
        self.assertTrue(hasattr(TaskApi, "run_process"))
