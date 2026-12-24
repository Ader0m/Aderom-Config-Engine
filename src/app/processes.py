# -*- coding: utf-8 -*-
"""Небольшой процессный исполнитель для CPU-heavy Python.

Потоки не дают ускорения на чистом Python из-за GIL, поэтому тяжёлые
операции выполняются в ``spawn``-пуле. Исполнитель не знает об операциях
``TaskService``: он принимает top-level worker и список payload'ов, а
прогресс и отмену сообщает через обычные callbacks родителя.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import queue
import threading

from core.api.parallel import (
    can_spawn_processes,
    create_process_pool,
    default_workers,
)

log = logging.getLogger(__name__)


class ProcessCancelled(RuntimeError):
    """Операция остановлена по запросу пользователя."""


def _worker_chunk(payload):
    """Выполнить один или несколько payload'ов в дочернем процессе.

    Функция top-level и picklable. ``worker`` тоже обязан быть top-level.
    """
    worker, jobs = payload
    return [worker(job) for job in jobs]


class ProcessExecutor:
    """Ленивый общий пул процессов для прикладных CPU-задач."""

    def __init__(self, settings=None, workers=None, budget=None):
        self._settings = settings
        self._fixed_workers = (
            max(1, int(workers)) if workers is not None else None
        )
        self._budget = budget
        self._lock = threading.RLock()
        self._pool = None
        self._pool_size = 0
        self._active = 0
        self._reconfigure_pending = False
        self._shutdown = False

    # -------------------------------------------------- настройки
    def workers(self) -> int:
        if self._fixed_workers is not None:
            return self._fixed_workers
        if self._settings is not None:
            return self._settings.process_workers()
        return default_workers("ACE_PROCESS_WORKERS")

    def can_spawn_processes(self) -> bool:
        """Можно ли безопасно поднять spawn-пул процессов."""
        return bool(can_spawn_processes())

    def reconfigure(self):
        """Применить новое число процессов при следующем запуске."""
        with self._lock:
            if self._budget is not None:
                self._budget.set_total(self.workers())
            self._reconfigure_pending = True
            if self._active == 0:
                self._close_pool_locked()

    # -------------------------------------------------- запуск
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
        """Выполнить ``worker(job)`` для каждого job.

        Возвращает список результатов в порядке завершения. Ошибка worker'а
        пробрасывается в родительский поток; для частичных ошибок worker
        должен сам вернуть результат с описанием ошибки.
        """
        jobs = list(jobs or ())
        if not jobs:
            return []
        if not callable(worker):
            raise TypeError("ProcessExecutor: worker должен быть callable")

        total = len(jobs)
        workers = max(1, self.workers())
        pool = None
        budget_granted = 0
        if workers > 1 and can_spawn_processes():
            wanted = min(workers, max(1, total))
            if self._budget is not None:
                budget_granted = self._budget.acquire(
                    wanted,
                    should_stop,
                )
                if budget_granted <= 0:
                    raise ProcessCancelled("Операция отменена")
            else:
                budget_granted = wanted

        try:
            with self._lock:
                if self._shutdown:
                    raise RuntimeError("ProcessExecutor остановлен")
                if self._reconfigure_pending and self._active == 0:
                    self._close_pool_locked()
                    self._reconfigure_pending = False
                self._active += 1
                if budget_granted:
                    pool = self._ensure_pool_locked(budget_granted)

            if pool is None:
                return self._map_sequential(
                    worker,
                    jobs,
                    progress=progress,
                    should_stop=should_stop,
                    label=label,
                )
            return self._map_pool(
                pool,
                worker,
                jobs,
                progress=progress,
                should_stop=should_stop,
                chunksize=max(1, int(chunksize or 1)),
                label=label,
                workers_limit=budget_granted,
            )
        finally:
            with self._lock:
                self._active = max(0, self._active - 1)
                if self._active == 0 and self._reconfigure_pending:
                    self._close_pool_locked()
                    self._reconfigure_pending = False
            if self._budget is not None and budget_granted:
                self._budget.release(budget_granted)

    # -------------------------------------------------- последовательно
    def _map_sequential(self, worker, jobs, progress, should_stop, label):
        results = []
        total = len(jobs)
        self._report(progress, 0, total, label)
        for index, job in enumerate(jobs, 1):
            if should_stop is not None and should_stop():
                raise ProcessCancelled("Операция отменена")
            results.append(worker(job))
            self._report(progress, index, total, label)
        return results

    # -------------------------------------------------- пул
    def _map_pool(
        self,
        pool,
        worker,
        jobs,
        progress,
        should_stop,
        chunksize,
        label,
        workers_limit=None,
    ):
        total = len(jobs)
        limit = max(1, int(workers_limit or self._pool_size or 1))
        # Не позволяем chunking'у схлопнуть маленькую пачку в один
        # процесс: параллелизм важнее экономии на IPC.
        effective_chunksize = min(
            chunksize,
            max(1, total // limit),
        )
        chunks = [
            (worker, tuple(jobs[index:index + effective_chunksize]))
            for index in range(0, total, effective_chunksize)
        ]
        results = []
        done = 0
        ready = queue.Queue()
        pending = set()
        next_index = 0
        # Один chunk занимает один процесс. Больше limit одновременно
        # запускать нельзя, иначе бюджет снова будет превышен.
        max_inflight = max(1, limit)

        def on_result(value):
            ready.put((True, value))

        def on_error(exc):
            ready.put((False, exc))

        def submit():
            nonlocal next_index
            while (
                next_index < len(chunks)
                and len(pending) < max_inflight
            ):
                result = pool.apply_async(
                    _worker_chunk,
                    (chunks[next_index],),
                    callback=on_result,
                    error_callback=on_error,
                )
                pending.add(result)
                next_index += 1

        self._report(progress, 0, total, label)
        submit()
        try:
            while pending:
                if should_stop is not None and should_stop():
                    for result in tuple(pending):
                        try:
                            result.cancel()
                        except Exception:
                            pass
                    raise ProcessCancelled("Операция отменена")
                try:
                    ok, payload = ready.get(timeout=0.2)
                except queue.Empty:
                    continue

                for result in tuple(pending):
                    if result.ready():
                        pending.discard(result)
                        break

                if not ok:
                    for result in tuple(pending):
                        try:
                            result.cancel()
                        except Exception:
                            pass
                    raise payload

                for value in payload:
                    results.append(value)
                    done += 1
                    self._report(progress, done, total, label)
                submit()
        except Exception:
            with self._lock:
                if self._pool is pool and self._active == 1:
                    self._close_pool_locked()
            raise
        return results

    # -------------------------------------------------- пул-служебное
    def _ensure_pool_locked(self, pool_size):
        if self._pool is not None:
            if pool_size <= self._pool_size or self._active > 1:
                return self._pool
            self._close_pool_locked()
        try:
            context = mp.get_context("spawn")
            self._pool = create_process_pool(
                context,
                processes=pool_size,
            )
            self._pool_size = pool_size
        except Exception:
            log.exception(
                "ProcessExecutor: не удалось создать пул процессов; "
                "задача будет выполнена последовательно"
            )
            self._pool = None
            self._pool_size = 0
        return self._pool

    def _close_pool_locked(self):
        pool = self._pool
        self._pool = None
        self._pool_size = 0
        if pool is None:
            return
        try:
            pool.terminate()
        except Exception:
            pass
        try:
            pool.join()
        except Exception:
            pass

    @staticmethod
    def _report(progress, done, total, label):
        if progress is None:
            return
        try:
            progress(done, total, label)
        except Exception:
            log.exception("ProcessExecutor: ошибка callback прогресса")

    # -------------------------------------------------- завершение
    def shutdown(self):
        with self._lock:
            self._shutdown = True
            self._close_pool_locked()
