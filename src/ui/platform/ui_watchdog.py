# -*- coding: utf-8 -*-
"""Watchdog блокировок UI-потока.

UI-поток каждые ``interval_ms`` обновляет heartbeat. Отдельный daemon-
поток замечает, что heartbeat не двигался дольше ``threshold_ms``, и
сохраняет стеки всех Python-потоков в момент блокировки: главного (UI) и
фоновых, чтобы было видно, какой поток/задача занял UI-поток или GIL.
Это дешёвая диагностика: в простое поток watchdog'а спит на
``Event.wait``.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
import traceback

from PyQt5.QtCore import QObject, QTimer, pyqtSignal

log = logging.getLogger(__name__)


def _format_frame_stack(frame):
    if frame is None:
        return "<стек недоступен>"
    text = "".join(traceback.format_stack(frame)).rstrip()
    return text or "<стек пуст>"


def format_thread_stacks(
    main_thread_id,
    *,
    watchdog_thread_id=None,
    frames=None,
    threads=None,
):
    """Отформатировать стеки главного и остальных Python-потоков."""
    if frames is None:
        frames = sys._current_frames()
    if threads is None:
        threads = list(threading.enumerate())
    else:
        threads = list(threads)

    entries = []
    seen = set()
    for thread in threads:
        ident = getattr(thread, "ident", None)
        if ident is None or ident in seen:
            continue
        if watchdog_thread_id is not None and ident == watchdog_thread_id:
            continue
        seen.add(ident)
        entries.append((
            0 if ident == main_thread_id else 1,
            str(getattr(thread, "name", "") or ""),
            ident,
            bool(getattr(thread, "daemon", False)),
            frames.get(ident),
        ))

    if main_thread_id is not None and main_thread_id not in seen:
        entries.insert(0, (
            0,
            "MainThread",
            main_thread_id,
            False,
            frames.get(main_thread_id),
        ))

    entries.sort(key=lambda item: (item[0], item[1], item[2]))
    if not entries:
        return "<стеки потоков недоступны>"

    lines = []
    for order, name, ident, daemon, frame in entries:
        if order == 0:
            header = "Главный поток (UI, id=%s):" % ident
        else:
            header = "Поток '%s' (id=%s%s):" % (
                name,
                ident,
                ", daemon" if daemon else "",
            )
        lines.append(header)
        lines.append(_format_frame_stack(frame))
    return "\n".join(lines)


def format_stall_report(
    delayed_seconds,
    main_thread_id,
    *,
    watchdog_thread_id=None,
    frames=None,
    threads=None,
):
    """Собрать диагностическое сообщение о блокировке UI-потока."""
    stacks = format_thread_stacks(
        main_thread_id,
        watchdog_thread_id=watchdog_thread_id,
        frames=frames,
        threads=threads,
    )
    return (
        "UI-поток заблокирован %.0f мс (снимок всех Python-потоков)\n%s"
        % (max(0.0, float(delayed_seconds)) * 1000.0, stacks)
    )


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
            text = format_stall_report(
                delayed,
                self._main_thread_id,
                watchdog_thread_id=threading.get_ident(),
            )
            log.warning(text)
            self.stall.emit(text)
