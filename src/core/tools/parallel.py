# -*- coding: utf-8 -*-
"""Общие helpers для фоновых вычислений.

Резолв, предсборка и декодирование иконок — Python-код, поэтому потоки не
дают ускорения из-за GIL: используется пул процессов. Здесь собраны
правила выбора числа воркеров и проверка, можно ли безопасно поднять
``spawn``-пул.
"""

from __future__ import annotations

import os
import sys
import threading

from multiprocessing.pool import Pool as _MpPool


class _SafeResultPool(_MpPool):
    """Пул процессов с безопасным чтением результатов.

    CPython 3.10 в ``Connection.recv()`` распаковывает сообщение через
    ``buf.getbuffer()``. Сборка мусора во время ``pickle.loads`` может
    очистить временный ``memoryview`` с экспортированным буфером и
    аварийно завершить процесс (gh-77894). ``SimpleQueue.get()`` читает
    через ``recv_bytes()`` и распаковывает обычные ``bytes``.
    """

    def _setup_queues(self):
        self._inqueue = self._ctx.SimpleQueue()
        self._outqueue = self._ctx.SimpleQueue()
        self._quick_put = self._inqueue._writer.send
        self._quick_get = self._outqueue.get


class ProcessBudget:
    """Общий лимит одновременно занятых процессных слотов.

    Бюджет не создаёт процессы сам. Его делят общий ``ProcessExecutor`` и
    ``PrebuildService``: каждый берёт слоты на время прохода и возвращает
    их после завершения. Это не даёт двум пулам одновременно занять
    больше процессоров, чем разрешено настройкой.
    """

    def __init__(self, total):
        self._condition = threading.Condition()
        self._total = max(1, int(total or 1))
        self._used = 0

    @property
    def total(self) -> int:
        with self._condition:
            return self._total

    @property
    def used(self) -> int:
        with self._condition:
            return self._used

    def set_total(self, total):
        """Изменить лимит; уже выданные слоты не отбираются."""
        with self._condition:
            self._total = max(1, int(total or 1))
            self._condition.notify_all()

    def acquire(self, wanted, stop_event=None) -> int:
        """Зарезервировать до ``wanted`` слотов.

        Возвращает фактически выданное число. Если ``stop_event``
        выставлен, ожидание прекращается и возвращается ``0``.
        """
        wanted = max(1, int(wanted or 1))
        with self._condition:
            while self._used >= self._total:
                if stop_event is not None and stop_event.is_set():
                    return 0
                self._condition.wait(timeout=0.2)
            granted = min(wanted, self._total - self._used)
            self._used += granted
            return granted

    def release(self, count):
        count = max(0, int(count or 0))
        if not count:
            return
        with self._condition:
            self._used = max(0, self._used - count)
            self._condition.notify_all()


def create_process_pool(
    context,
    *,
    processes,
    initializer=None,
    initargs=(),
):
    """Единый вход создания spawn-пулов для приложения и prebuild."""
    return _SafeResultPool(
        processes=processes,
        initializer=initializer,
        initargs=tuple(initargs or ()),
        context=context,
    )


def default_workers(env_var, max_workers=None) -> int:
    """Число процессов по умолчанию.

    Берётся ``env_var``, если он задан, иначе ~75% логических CPU, но
    минимум один остаётся системе/UI. ``max_workers`` ограничивает пул
    сверху (например, для мелких задач вроде иконок).
    """
    env = os.environ.get(env_var)
    if env:
        try:
            return max(1, int(env))
        except ValueError:
            pass

    cpu = os.cpu_count() or 1
    if cpu <= 1:
        return 1

    workers = max(1, min(cpu - 1, int(cpu * 0.75)))
    if max_workers is not None:
        workers = min(max_workers, workers)
    return workers


def can_spawn_processes() -> bool:
    """Можно ли безопасно поднять ``spawn``-пул.

    Из ``python -c``/stdin дочерний процесс не сможет импортировать
    ``__main__`` и зависнет навсегда. В замороженном приложении spawn
    работает только при вызове ``multiprocessing.freeze_support()`` в
    точке входа; composition root делает это до создания пулов.
    """
    if getattr(sys, "frozen", False):
        return True

    main = sys.modules.get("__main__")
    path = getattr(main, "__file__", None)
    if not path:
        return False
    if str(path).startswith("<"):
        return False
    return True
