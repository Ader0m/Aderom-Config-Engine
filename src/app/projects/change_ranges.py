# -*- coding: utf-8 -*-
"""Чистые операции над диапазонами изменённых строк.

Модуль не считает diff: он только разворачивает готовые полуинтервалы
``(start, end)`` в номера строк и обратно. Расчёт diff живёт в
:mod:`app.projects.line_changes` и выполняется в app/фоне.
"""

from __future__ import annotations

from typing import Iterable, Tuple


def line_numbers_to_ranges(
    lines: Iterable[int],
) -> Tuple[Tuple[int, int], ...]:
    """Схлопнуть номера строк в полуинтервалы без пересечений."""
    values = sorted({int(line) for line in lines or () if int(line) >= 0})
    if not values:
        return ()
    ranges = []
    start = previous = values[0]
    for line in values[1:]:
        if line == previous + 1:
            previous = line
            continue
        ranges.append((start, previous + 1))
        start = previous = line
    ranges.append((start, previous + 1))
    return tuple(ranges)


def expand_change_ranges(ranges, line_count=None) -> set:
    """Развернуть диапазоны в номера строк для Scintilla-маркеров."""
    lines = set()
    for start, end in ranges or ():
        for line in range(int(start), int(end)):
            if line_count is not None and line >= int(line_count):
                break
            if line >= 0:
                lines.add(line)
    return lines


__all__ = [
    "expand_change_ranges",
    "line_numbers_to_ranges",
]
