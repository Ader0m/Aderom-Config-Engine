# -*- coding: utf-8 -*-
"""Плановый сборщик циклического мусора в главном (UI) потоке.

Автоматическая сборка поколений CPython может сработать в рабочем потоке
``TaskService``. Если в это время в куче есть циклы с ``PyQt5``-обёртками,
их финализация происходит не в UI-потоке и приводит к access violation.
Поэтому автоматический GC отключается, а поколения собираются явно
таймером, привязанным к потоку QApplication.
"""

from __future__ import annotations

import gc

from PyQt5.QtCore import QThread, QTimer


DEFAULT_TICK_MS = 500
DEFAULT_FULL_EVERY = 20


class MainThreadGcScheduler:
    """Отключить авто-GC и собирать мусор только в потоке приложения."""

    def __init__(
        self,
        app,
        *,
        tick_ms=DEFAULT_TICK_MS,
        full_every=DEFAULT_FULL_EVERY,
    ):
        self._app = app
        self._thread = app.thread()
        self._full_every = max(1, int(full_every or 1))
        self._ticks = 0
        self._closed = False
        self._previous_enabled = bool(gc.isenabled())
        gc.disable()
        self._timer = QTimer(app)
        self._timer.setInterval(max(1, int(tick_ms or 1)))
        self._timer.timeout.connect(self._collect)
        self._timer.start()

    @property
    def previous_enabled(self):
        """Был ли автоматический GC включён до запуска планировщика."""
        return bool(self._previous_enabled)

    @property
    def full_every(self):
        return int(self._full_every)

    @property
    def is_active(self):
        return not self._closed and self._timer.isActive()

    def _on_ui_thread(self):
        return QThread.currentThread() is self._thread

    def _collect(self):
        if self._closed or not self._on_ui_thread():
            return
        self._ticks += 1
        if self._ticks % self._full_every == 0:
            gc.collect()
        else:
            gc.collect(0)

    def collect_now(self):
        """Явно собрать полный мусор, только если вызов в UI-потоке."""
        if self._closed or not self._on_ui_thread():
            return 0
        return int(gc.collect() or 0)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        try:
            self._timer.timeout.disconnect(self._collect)
        except (TypeError, RuntimeError):
            pass
        if self._on_ui_thread():
            gc.collect()
        if self._previous_enabled:
            gc.enable()


__all__ = ["DEFAULT_FULL_EVERY", "DEFAULT_TICK_MS", "MainThreadGcScheduler"]
