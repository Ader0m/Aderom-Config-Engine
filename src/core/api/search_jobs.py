# -*- coding: utf-8 -*-
"""Проекция ядрового движка поиска для процессного выполнения.

Единственная реализация проверки файла и агрегации — в
``core.tools.text_search``; этот модуль отдаёт их композиционному корню
и ``app.search`` без дублирования логики.
"""

from __future__ import annotations

from core.tools.text_search import (
    DEFAULT_MAX_RESULT_FILES,
    TextSearchMatch,
    TextSearchResult,
    collect_text_search_targets,
    search_text_file_job,
    search_text_files,
)


__all__ = [
    "DEFAULT_MAX_RESULT_FILES",
    "TextSearchMatch",
    "TextSearchResult",
    "collect_text_search_targets",
    "search_text_file_job",
    "search_text_files",
]
