# -*- coding: utf-8 -*-
"""Watchdog блокировок UI-потока.

UI-поток каждые ``interval_ms`` обновляет heartbeat. Отдельный daemon-
поток замечает, что heartbeat не двигался дольше ``threshold_ms``, и
сохраняет стек главного потока в момент блокировки. Это дешёвая
диагностика: в простое поток watchdog'а спит на ``Event.wait``.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
import traceback

from PyQt5.QtCore import QObject, QTimer, pyqtSignal

log = logging.getLogger(__name__)


class UiStallWatchdog(QObject):
    """Сообщать о паузах UI-потока длиннее порога."""

    stall = pyqtSignal(str)

    def __init__(
        self,
        parent=None,
        threshold_ms=100,
        interval_ms=50,
        poll_ms=100,
    ):
        super().__init__(parent)
        self._threshold = max(1, int(threshold_ms)) / 1000.0
        self._poll = max(0.01, int(poll_ms) / 1000.0)
        self._main_thread_id = threading.get_ident()
        self._heartbeat = time.monotonic()
        self._last_report = 0.0
        self._stop = threading.Event()
        self._thread = None
        self._stopped = False

        self._timer = QTimer(self)
        self._timer.setInterval(max(1, int(interval_ms)))
        self._timer.timeout.connect(self._tick)

    def start(self):
        if self._stopped:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._heartbeat = time.monotonic()
        self._stop.clear()
        self._timer.start()
        self._thread = threading.Thread(
            target=self._run,
            name="ace-ui-watchdog",
            daemon=True,
        )
        self._thread.start()

    def stop(self):
        self._stopped = True
        self._timer.stop()
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=1.0)

    def _tick(self):
        self._heartbeat = time.monotonic()

    def _run(self):
        while not self._stop.wait(self._poll):
            now = time.monotonic()
            delayed = now - self._heartbeat
            if delayed < self._threshold:
                continue
            # Не заливаем лог одной и той же паузой.
            if now - self._last_report < max(1.0, self._threshold * 5):
                continue
            self._last_report = now
            frame = sys._current_frames().get(self._main_thread_id)
            stack = (
                "".join(traceback.format_stack(frame))
                if frame is not None
                else "<main thread frame unavailable>"
            )
            text = (
                "UI-поток заблокирован %.0f мс\n%s"
                % (delayed * 1000.0, stack)
            )
            log.warning(text)
            self.stall.emit(text)
