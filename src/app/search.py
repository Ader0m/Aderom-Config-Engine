# -*- coding: utf-8 -*-
"""Процессный полнотекстовый поиск по VFS.

Список файлов и overlay собираются в родителе, а чтение и сравнение
каждого файла выполняются в общем ``ProcessExecutor``. Так прогресс и
отмена остаются у ``TaskService``, а CPU-часть поиска не держит GIL.
"""

from __future__ import annotations

from core.api.search_jobs import (
    DEFAULT_MAX_RESULT_FILES,
    TextSearchResult,
    collect_text_search_targets,
    search_text_file_job,
)


class VfsSearchService:
    """Поиск по содержимому VFS с процессным выполнением файлов."""

    def __init__(self, process_executor, chunksize=4):
        self._process_executor = process_executor
        self._chunksize = max(1, int(chunksize or 1))

    def search(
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
        needle = str(query or "")
        snapshot_id = str(snapshot_id or "")
        overlay_revision = str(overlay_revision or "")
        if not needle:
            return TextSearchResult(
                query="",
                files_scanned=0,
                matches=(),
                snapshot_id=snapshot_id,
                overlay_revision=overlay_revision,
            )
        root = getattr(forest, "scan_dir", None)
        if root is None:
            return TextSearchResult(
                query=needle,
                files_scanned=0,
                matches=(),
                snapshot_id=snapshot_id,
                overlay_revision=overlay_revision,
            )
        if self._process_executor is None:
            raise RuntimeError("Процессный поиск по VFS недоступен")

        targets = collect_text_search_targets(
            root,
            source_files=source_files,
        )
        if not targets:
            return TextSearchResult(
                query=needle,
                files_scanned=0,
                matches=(),
                snapshot_id=snapshot_id,
                overlay_revision=overlay_revision,
            )

        jobs = [
            (
                str(path),
                relative_path,
                overlay_text,
                needle,
                bool(case_sensitive),
            )
            for path, relative_path, overlay_text in targets
        ]
        results = self._process_executor.map(
            search_text_file_job,
            jobs,
            chunksize=self._chunksize,
            progress=progress,
            should_stop=should_stop,
            label="Поиск по VFS",
        )

        found = []
        matched_files = 0
        matched_total = 0
        scanned = 0
        limit = int(max_files or 0)
        for match, scanned_count, error in results:
            scanned += int(scanned_count or 0)
            if error and log is not None:
                log("поиск по VFS: %s" % error)
            if match is None:
                continue
            matched_files += 1
            matched_total += match.matches
            if not limit or len(found) < limit:
                found.append(match)

        result = TextSearchResult(
            query=needle,
            files_scanned=scanned,
            matches=tuple(found),
            snapshot_id=snapshot_id,
            overlay_revision=overlay_revision,
            matched_files=matched_files,
            matched_total=matched_total,
            truncated=bool(limit and matched_files > len(found)),
        )
        if log is not None:
            log(
                "поиск по VFS: проверено файлов %d, совпадений %d в %d"
                % (result.files_scanned, result.total_matches, result.files_matched)
            )
            if result.truncated:
                log(
                    "поиск по VFS: показано файлов %d из %d"
                    % (len(result.matches), result.files_matched)
                )
        return result
