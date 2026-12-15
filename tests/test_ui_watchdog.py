# -*- coding: utf-8 -*-
"""Диагностика watchdog: в отчёт попадают все Python-потоки."""

import threading
import unittest
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from ui.platform.ui_watchdog import format_stall_report


class UiWatchdogReportTest(unittest.TestCase):
    def test_stall_report_includes_main_and_other_thread_stacks(self):
        started = threading.Event()
        release = threading.Event()

        def worker():
            started.set()
            release.wait(2.0)

        thread = threading.Thread(
            target=worker,
            name="ace-task-test",
            daemon=True,
        )
        thread.start()
        try:
            self.assertTrue(started.wait(1.0))
            text = format_stall_report(
                0.75,
                threading.get_ident(),
                watchdog_thread_id=-1,
            )
        finally:
            release.set()
            thread.join(1.0)

        self.assertIn("UI-поток заблокирован 750 мс", text)
        self.assertIn("Главный поток (UI", text)
        self.assertIn("test_stall_report_includes_main_and_other_thread_stacks", text)
        self.assertIn("Поток 'ace-task-test'", text)
        self.assertIn("daemon", text)

    def test_watchdog_thread_is_excluded_from_report(self):
        main_id = threading.get_ident()
        watchdog_id = main_id + 1000
        text = format_stall_report(
            0.2,
            main_id,
            watchdog_thread_id=watchdog_id,
            frames={},
            threads=[
                SimpleNamespace(
                    ident=main_id,
                    name="MainThread",
                    daemon=False,
                ),
                SimpleNamespace(
                    ident=watchdog_id,
                    name="ace-ui-watchdog",
                    daemon=True,
                ),
            ],
        )
        self.assertIn("Главный поток (UI", text)
        self.assertNotIn("ace-ui-watchdog", text)

    def test_missing_frame_is_reported(self):
        text = format_stall_report(
            0.2,
            main_thread_id=123456789,
            watchdog_thread_id=-1,
            frames={},
            threads=[],
        )
        self.assertIn("Главный поток (UI", text)
        self.assertIn("<стек недоступен>", text)


if __name__ == "__main__":
    unittest.main()
