# -*- coding: utf-8 -*-
"""Единый контракт фоновых задач death_loot."""

from __future__ import annotations

VFS_DEPENDENCY_KEYS = ("vfs.rebuild", "vfs.prebuild")


def build_loot_model_process_job(sections):
    """Top-level process worker: построить модель лута из resolved-секций."""
    from .domain import build_loot_model

    return build_loot_model(sections)


def search_loot_model_process_job(payload):
    """Top-level process worker: общий поиск по всем секциям лута."""
    from .domain import search_loot_model

    model, meta_payload, query, kinds, known_sections = payload
    return search_loot_model(
        model,
        meta_payload,
        query,
        kinds,
        known_sections,
    )


class TaskRunnerMixin:
    """Единый ``_run_task``/``_run_process`` для модуля."""

    def _run_task(
        self,
        work,
        on_done=None,
        *,
        operation_key,
        title,
        on_log=None,
        depends_on=(),
        on_error=None,
    ):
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
        on_log=None,
        depends_on=(),
        on_error=None,
    ):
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

    def _vfs_dependencies(self):
        return tuple(
            key
            for key in VFS_DEPENDENCY_KEYS
            if self.ctx.tasks.operation_active(key)
        )
