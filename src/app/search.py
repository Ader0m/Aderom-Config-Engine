# -*- coding: utf-8 -*-
"""Процессный адаптер единого движка полнотекстового поиска по VFS.

Сбор целей, проверка запроса, проверка файлов, агрегация и ограничение
результата принадлежат ``core.tools.text_search.search_text_files``.
Здесь только исполнение пачки файлов в общем ``ProcessExecutor``: прогресс
и отмена остаются у ``TaskService``, а CPU-часть поиска не держит GIL.
"""

from __future__ import annotations

from core.api.search_jobs import (
    DEFAULT_MAX_RESULT_FILES,
    TextSearchResult,
    search_text_file_job,
    search_text_files,
)


class VfsSearchService:
    """Поиск по содержимому VFS с процессным выполнением файлов."""

    def __init__(self, process_executor, chunksize=4):
        self._process_executor = process_executor
        self._chunksize = max(1, int(chunksize or 1))

    def search_text(
        self,
        forest,
        query,
        *,
        source_files=None,
        case_sensitive=False,
        log=None,
        progress=None,
        should_stop=None,
        snapshot_id="",
        overlay_revision="",
        max_files=DEFAULT_MAX_RESULT_FILES,
    ) -> TextSearchResult:
        if self._process_executor is None:
            raise RuntimeError("Процессный поиск по VFS недоступен")
        root = getattr(forest, "scan_dir", None)
        return search_text_files(
            root,
            query,
            source_files=source_files,
            case_sensitive=case_sensitive,
            log=log,
            cancel_check=should_stop,
            progress=progress,
            snapshot_id=snapshot_id,
            overlay_revision=overlay_revision,
            max_files=max_files,
            executor=self._run_jobs,
        )

    def _run_jobs(
        self,
        jobs,
        *,
        progress=None,
        should_stop=None,
        label="",
    ):
        return self._process_executor.map(
            search_text_file_job,
            jobs,
            chunksize=self._chunksize,
            progress=progress,
            should_stop=should_stop,
            label=label,
        )
