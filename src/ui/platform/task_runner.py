# -*- coding: utf-8 -*-
"""Единый контракт запуска фоновых задач для UI-контроллеров платформы.

Задачи выполняет только ``TaskService`` (``self.tasks``). Помощник не
держит собственных in-flight-флагов и поколений: single-flight, отмена и
состояние операции принадлежат ``TaskService``/``OperationRegistry``.
"""

from __future__ import annotations

VFS_DEPENDENCY_KEYS = ("vfs.rebuild", "vfs.prebuild")


def active_vfs_dependencies(operations, *, include_prebuild=True):
    """Активные операции сборки VFS на момент постановки задачи.

    Возвращает кортеж ключей в каноническом порядке. Пустой кортеж
    означает, что ждать нечего; ``None`` здесь не используется — его
    возвращает только провайдер, который различает «дерева нет».
    """
    keys = (
        VFS_DEPENDENCY_KEYS
        if include_prebuild
        else VFS_DEPENDENCY_KEYS[:1]
    )
    return tuple(
        key for key in keys if operations.is_active(key)
    )


class TaskRunnerMixin:
    """Единый ``_run_task`` для ui-контроллеров поверх ``self.tasks``.

    Контракт:

    - ``operation_key``, ``title``, ``owner`` обязательны и передаются
      в ``TaskService`` как есть;
    - ``depends_on`` передаётся только когда он задан (включая callable
      провайдер, который сам различает ``None`` и ``()``);
    - ``on_log`` передаётся только когда задан;
    - ``cancel_handle`` — прошлый handle операции того же семейства:
      отменяется кооперативно до запуска новой;
    - при ошибке запуска вызывается ``on_error(exc)`` (если задан), а
      результат — ``False``; при успешном запуске возвращается handle
      (или ``True``, если адаптер задач его не вернул).
    """

    def _run_task(
        self,
        work,
        on_done=None,
        *,
        operation_key,
        title,
        owner=None,
        on_log=None,
        depends_on=None,
        cancel_handle=None,
        on_error=None,
    ):
        self._cancel_task_handle(cancel_handle)
        dependencies = depends_on if depends_on is not None else ()
        try:
            handle = self.tasks.run(
                work,
                on_done=on_done,
                on_log=on_log,
                operation_key=operation_key,
                title=title,
                owner=owner,
                depends_on=dependencies,
            )
        except Exception as exc:
            if on_error is not None:
                on_error(exc)
            return False
        return handle if handle is not None else True

    @staticmethod
    def _cancel_task_handle(handle):
        if handle is None or handle is True or handle is False:
            return
        handle.cancel()
