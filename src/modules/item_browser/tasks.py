# -*- coding: utf-8 -*-
"""Единый контракт фоновых задач item_browser.

Single-flight, отмена и зависимости принадлежат ``ctx.tasks``;
модуль не держит собственных очередей и поколений.
"""

from __future__ import annotations

VFS_DEPENDENCY_KEYS = ("vfs.rebuild", "vfs.prebuild")


def extract_sections_job(payload):
    """Top-level process worker: найти блоки нескольких секций за один раз.

    Полный resolved-текст передаётся в дочерний процесс один раз на весь
    пакет обновления, а не по разу на каждую секцию.
    """
    from sdk.features.documents import section_block

    text, sections = payload
    result = []
    for section in tuple(sections or ()):
        found = section_block(text, section)
        if found is None:
            continue
        result.append((str(section), found[0], int(found[1] or 0)))
    return result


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

    def _run_process(
        self,
        fn,
        *args,
        on_done=None,
        operation_key,
        title,
        owner=None,
        on_log=None,
        depends_on=(),
        cancel_handle=None,
        on_error=None,
    ):
        """CPU-heavy задача через ProcessExecutor, без GIL UI-потока."""
        self._cancel_task_handle(cancel_handle)
        try:
            handle = self.ctx.tasks.run_process(
                fn,
                *args,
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
