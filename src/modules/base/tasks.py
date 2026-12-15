# -*- coding: utf-8 -*-
"""Единый контракт фоновых задач базового модуля.

Модуль не импортирует платформу: ``ctx.tasks`` сам подставляет owner
модуля, а single-flight, отмена и состояние операции принадлежат
``TaskService``. Локальные флаги запуска и поколения не используются.
"""

from __future__ import annotations

VFS_DEPENDENCY_KEYS = ("vfs.rebuild", "vfs.prebuild")


class TaskRunnerMixin:
    """Единый ``_run_task`` и helper зависимостей VFS для модуля."""

    def _run_task(
        self,
        work,
        on_done=None,
        *,
        operation_key,
        title,
        owner=None,
        on_log=None,
        depends_on=(),
        cancel_handle=None,
        on_error=None,
    ):
        self._cancel_task_handle(cancel_handle)
        try:
            handle = self.ctx.tasks.run(
                work,
                on_done=on_done,
                on_log=on_log,
                operation_key=operation_key,
                title=title,
                depends_on=depends_on if depends_on else (),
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

    def _vfs_dependencies(self, *, include_prebuild=True):
        keys = (
            VFS_DEPENDENCY_KEYS
            if include_prebuild
            else VFS_DEPENDENCY_KEYS[:1]
        )
        return tuple(
            key
            for key in keys
            if self.ctx.tasks.operation_active(key)
        )
