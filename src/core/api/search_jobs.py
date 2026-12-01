# -*- coding: utf-8 -*-
"""Процессные worker'ы полнотекстового поиска по VFS."""

from __future__ import annotations

from pathlib import Path

from core.tools.fs import read_text_safe
from core.tools.text_search import (
    DEFAULT_MAX_RESULT_FILES,
    TextSearchMatch,
    TextSearchResult,
    collect_text_search_targets,
    scan_text_file,
)


def search_text_file_job(payload):
    """Проверить один файл в дочернем процессе.

    Возвращает ``(match_or_none, scanned_count, error_or_none)``.
    """
    path, relative_path, text, query, case_sensitive = payload
    path = Path(path)
    if text is None:
        try:
            text = read_text_safe(path)
        except OSError as exc:
            return None, 0, str(exc)
    match = scan_text_file(
        path,
        relative_path,
        text,
        query,
        case_sensitive,
    )
    return match, 1, None


__all__ = [
    "DEFAULT_MAX_RESULT_FILES",
    "TextSearchMatch",
    "TextSearchResult",
    "collect_text_search_targets",
    "search_text_file_job",
]
