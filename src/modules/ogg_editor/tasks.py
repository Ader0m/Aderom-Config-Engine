# -*- coding: utf-8 -*-
"""Единый контракт фоновых задач ogg_editor.

Задачи идут только через ``ctx.tasks``; single-flight и отмена остаются
у ``TaskService``. Для операций, заменяющих прошлый результат, в
``operation_key`` входит уникальный токен запроса, а прошлый handle
отменяется кооперативно.
"""

from __future__ import annotations


class TaskRunnerMixin:
    """Единый ``_run_task`` для модуля, окна и вкладки OGG."""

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
