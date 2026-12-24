# -*- coding: utf-8 -*-
"""Циклический GC выполняется только в главном потоке приложения."""

import gc
import threading
import unittest
from unittest import mock

from tests.support import SRC  # noqa: F401

from PyQt5.QtCore import QEventLoop, QTimer

from tests.qt_support import qapp
from ui.platform import gc_scheduler as gc_scheduler_module
from ui.platform.gc_scheduler import MainThreadGcScheduler

_app = qapp()


class MainThreadGcSchedulerTest(unittest.TestCase):
    def test_scheduler_disables_auto_gc_and_collects_on_main_thread(self):
        was_enabled = gc.isenabled()
        self.addCleanup(
            lambda: gc.enable() if was_enabled else gc.disable()
        )
        calls = []
        original_collect = gc.collect

        def recording_collect(generation=None):
            calls.append((generation, threading.get_ident()))
            if generation is None:
                return original_collect()
            return original_collect(generation)

        with mock.patch.object(
            gc_scheduler_module.gc,
            "collect",
            side_effect=recording_collect,
        ):
            scheduler = MainThreadGcScheduler(
                _app,
                tick_ms=5,
                full_every=2,
            )
            try:
                self.assertFalse(gc.isenabled())
                self.assertTrue(scheduler.is_active)
                loop = QEventLoop()
                QTimer.singleShot(80, loop.quit)
                loop.exec_()
            finally:
                scheduler.close()
                scheduler.close()

        self.assertFalse(scheduler.is_active)
        self.assertEqual(gc.isenabled(), was_enabled)
        self.assertTrue(calls)
        main_ident = threading.get_ident()
        self.assertTrue(all(ident == main_ident for _, ident in calls))
        generations = [generation for generation, _ in calls]
        self.assertIn(0, generations)
        self.assertIn(None, generations)

    def test_close_is_idempotent_and_restores_previous_gc_state(self):
        was_enabled = gc.isenabled()
        self.addCleanup(
            lambda: gc.enable() if was_enabled else gc.disable()
        )
        scheduler = MainThreadGcScheduler(_app, tick_ms=1000)
        self.assertFalse(gc.isenabled())
        scheduler.close()
        self.assertEqual(gc.isenabled(), was_enabled)
        scheduler.close()
        self.assertEqual(gc.isenabled(), was_enabled)


if __name__ == "__main__":
    unittest.main()
