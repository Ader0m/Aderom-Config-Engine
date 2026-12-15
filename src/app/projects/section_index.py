# -*- coding: utf-8 -*-
"""Канонический индекс секций и затронутая область изменения текста.

Индекс строится по неизменяемой базе черновика один раз, а для
сохранения вычисляется только список секций, затронутых дельтой. Это
позволяет уведомлять зависимые модули без полного пересканирования
файла в каждом модуле.
"""

from __future__ import annotations

import threading
import time

from core.api.documents import parse_section_header

from .text_delta import compute_line_edits


class SectionIndex:
    """Кэш заголовков секций базы и расчёт затронутых секций."""

    def __init__(self):
        self._lock = threading.RLock()
        # path_key -> (original_text, headers[(line0, name)])
        self._headers = {}

    @staticmethod
    def _scan_headers(text):
        value = str(text or "")
        if not value:
            return ()
        result = []
        for index, raw_line in enumerate(value.splitlines()):
            if index % 8192 == 0:
                time.sleep(0)
            line = raw_line.strip()
            if not line:
                continue
            header = parse_section_header(line)
            if header is None:
                continue
            name = str(header[1] or "").strip().lower()
            if name:
                result.append((index, name))
        return tuple(result)

    def _base_headers(self, key, original_text):
        original = str(original_text or "")
        with self._lock:
            cached = self._headers.get(key)
            if cached is not None and cached[0] is original:
                return cached[1]
        headers = self._scan_headers(original)
        with self._lock:
            self._headers[key] = (original, headers)
        return headers

    def invalidate(self, key=None):
        with self._lock:
            if key is None:
                self._headers.clear()
            else:
                self._headers.pop(key, None)

    @staticmethod
    def _inserted_line_count(text) -> int:
        value = str(text or "")
        if not value:
            return 0
        return len(value.splitlines(keepends=True))

    @classmethod
    def _advance_headers(cls, headers, edits):
        """Сдвинуть заголовки базы на дельту без пересканирования текста."""
        result = []
        position = 0
        shift = 0
        total = len(headers)
        for edit in edits:
            start = int(edit["start"])
            end = int(edit["end"])
            text = str(edit.get("text") or "")
            while position < total and headers[position][0] < start:
                line0, name = headers[position]
                result.append((line0 + shift, name))
                position += 1
            while position < total and headers[position][0] < end:
                position += 1
            for offset, raw_line in enumerate(text.splitlines()):
                header = parse_section_header(raw_line.strip())
                if header is None:
                    continue
                name = str(header[1] or "").strip().lower()
                if name:
                    result.append((start + shift + offset, name))
            shift += cls._inserted_line_count(text) - (end - start)
        while position < total:
            line0, name = headers[position]
            result.append((line0 + shift, name))
            position += 1
        result.sort(key=lambda item: item[0])
        return tuple(result)

    @staticmethod
    def _affected_sections(headers, total_lines, edits):
        affected = set()
        for edit in edits:
            start = int(edit["start"])
            end = int(edit["end"])
            # Секция в точке вставки/замены и соседняя слева: правка на
            # границе секций могла перенести строку в предыдущую секцию.
            probes = (start, max(0, start - 1), max(0, end - 1))
            for probe in probes:
                for idx, (line0, name) in enumerate(headers):
                    next_line = (
                        headers[idx + 1][0]
                        if idx + 1 < len(headers)
                        else total_lines
                    )
                    if line0 <= probe < next_line:
                        affected.add(name)
                        break
            for idx, (line0, name) in enumerate(headers):
                next_line = (
                    headers[idx + 1][0]
                    if idx + 1 < len(headers)
                    else total_lines
                )
                if line0 < end and next_line > start:
                    affected.add(name)
            # Новые заголовки секций внутри вставленного текста.
            for raw_line in str(edit.get("text") or "").splitlines():
                header = parse_section_header(raw_line.strip())
                if header is None:
                    continue
                name = str(header[1] or "").strip().lower()
                if name:
                    affected.add(name)
        return affected

    def changed_sections(self, key, base_text, current_text):
        """Вернуть секции, затронутые переходом ``base_text`` → ``current_text``.

        Заголовки базы кэшируются, а заголовки нового состояния строятся
        применением той же линейной дельты. Поэтому повторные сохранения
        не сканируют весь файл заново и не отдают секции, изменённые в
        прошлых сохранениях.
        """
        base = str(base_text or "")
        current = str(current_text or "")
        if base == current:
            return ()
        headers = self._base_headers(key, base)
        edits = compute_line_edits(base, current)
        if not headers and not edits:
            return ()
        affected = self._affected_sections(
            headers,
            base.count("\n") + 1,
            edits,
        )
        current_headers = self._advance_headers(headers, edits)
        with self._lock:
            self._headers[key] = (current, current_headers)
        return tuple(sorted(affected))


__all__ = ["SectionIndex"]
