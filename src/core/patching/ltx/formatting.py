# -*- coding: utf-8 -*-
"""Выравнивание отступов в полной копии LTX-файла для патча.

Полная копия Override сохраняет форматирование файла-победителя. В
модифицированных сборках соседние строки одной секции часто имеют разный
отступ: часть строк с табуляцией, часть без неё. Кроме того, у вставленных
ключей может не быть выравнивания перед ``=``. Патч-мод при этом выглядит
неопрятно, хотя LTX-семантика от ведущих пробелов не зависит.

Модуль меняет только пробелы/табы перед ключом и между ключом и ``=``.
Значения, комментарии, `#include` и порядок строк остаются прежними.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import List, Tuple

from core.patching.ltx.document import (
    parse_key_line,
    parse_section_header,
)
from core.tools.fs import strip_comments

_TAB_WIDTH = 4


@dataclass
class _Entry:
    index: int
    body: str
    ending: str
    leading: str
    key: str
    separator: str


def _split_line_ending(line: str) -> Tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def _leading_indent(body: str) -> str:
    stripped = body.lstrip()
    return body[: len(body) - len(stripped)]


def _display_width(text: str) -> int:
    return len(str(text).expandtabs(_TAB_WIDTH))


def _entry_line(body: str):
    """Вернуть ``(raw_value, has_value)`` для строки-ключа или ``None``."""
    clean = strip_comments(body).strip()
    if not clean or clean.startswith("#"):
        return None

    parsed = parse_key_line(clean)
    if parsed is None:
        return None

    operation, _key, raw_value, has_value = parsed
    if operation == "set" and not has_value:
        # Обычная строка без '=' — не ключ. Удаление ``!key`` и
        # операции списка ``>key``/``<key`` сюда не попадают.
        return None
    return raw_value, has_value


def _toggle_quotes(text: str, inside: bool) -> bool:
    """Переключить состояние кавычки с учётом экранирования."""
    escaped = False
    for char in text:
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"':
            inside = not inside
    return inside


def _collect_entries(
    lines: List[str],
    start: int,
    end: int,
) -> List[_Entry]:
    entries: List[_Entry] = []
    in_quote = False

    for index in range(start, end):
        body, ending = _split_line_ending(lines[index])

        if in_quote:
            # Многострочное значение: ведущие пробелы — часть значения.
            in_quote = _toggle_quotes(body, True)
            continue

        parsed = _entry_line(body)
        if parsed is None:
            continue

        raw_value, has_value = parsed
        eq_index = body.find("=")
        if eq_index == -1:
            continue

        leading = _leading_indent(body)
        key_part = body[len(leading):eq_index]
        key = key_part.rstrip()
        separator = key_part[len(key):]
        entries.append(
            _Entry(
                index=index,
                body=body,
                ending=ending,
                leading=leading,
                key=key,
                separator=separator,
            )
        )
        if has_value:
            in_quote = _toggle_quotes(raw_value, False)

    return entries


def _normalize_indentation(
    lines: List[str],
    entries: List[_Entry],
) -> None:
    if not entries:
        return

    # Применяем самый частый отступ секции. Если все строки без отступа,
    # добавляем базовую табуляцию: ключи должны быть визуально вложены
    # в секцию, даже если исходный файл был совсем без отступов.
    counts = Counter(entry.leading for entry in entries)
    target = counts.most_common(1)[0][0] or "\t"

    for entry in entries:
        if entry.leading == target:
            continue
        entry.body = target + entry.body[len(entry.leading):]
        entry.leading = target
        lines[entry.index] = entry.body + entry.ending


def _padding_for_tabs(prefix: str, target: int) -> str:
    """Добрать колонку табами, затем пробелами."""
    column = _display_width(prefix)
    chunks = []
    while True:
        next_stop = (column // _TAB_WIDTH + 1) * _TAB_WIDTH
        if next_stop > target:
            break
        chunks.append("\t")
        column = next_stop
    chunks.append(" " * (target - column))
    return "".join(chunks)


def _align_separators(
    lines: List[str],
    entries: List[_Entry],
) -> None:
    if len(entries) < 2:
        return

    # Выравнивание задают строки, где перед '=' уже есть отступ. Строки
    # с одиночным пробелом (только что вставленные ключи) не должны
    # сбивать колонку. Если в секции выравнивания нет совсем, не трогаем
    # разделители: короткие файлы и тесты сохраняют исходный вид.
    padded = [
        entry
        for entry in entries
        if len(entry.separator) > 1 or "\t" in entry.separator
    ]
    if not padded:
        return

    tab_style = sum(
        1 for entry in padded if "\t" in entry.separator
    ) > sum(1 for entry in padded if "\t" not in entry.separator)
    columns = Counter(
        _display_width(entry.body[: entry.body.find("=")])
        for entry in padded
    )
    target = columns.most_common(1)[0][0]

    # Минимум один пробел/таб перед '=' и колонка не должна быть
    # меньше самого длинного ключа.
    target = max(
        target,
        1 + max(
            _display_width(entry.leading + entry.key)
            for entry in entries
        ),
    )

    for entry in entries:
        eq_index = entry.body.find("=")
        if eq_index == -1:
            continue
        prefix = entry.leading + entry.key
        if tab_style:
            padding = _padding_for_tabs(prefix, target)
        else:
            padding = " " * (
                target - _display_width(prefix)
            )
        entry.body = prefix + padding + entry.body[eq_index:]
        lines[entry.index] = entry.body + entry.ending


def _format_section_body(lines: List[str], start: int, end: int) -> None:
    entries = _collect_entries(lines, start, end)
    if not entries:
        return
    _normalize_indentation(lines, entries)
    _align_separators(lines, entries)


def format_ltx_indentation(text: str) -> str:
    """Выровнять отступы и ``=`` внутри каждой секции LTX-текста.

    Ориентир — форматирование окружающих строк секции. Самый частый
    отступ и колонка ``=`` применяются ко всем ключевым строкам; если
    отступов нет совсем, используется базовая табуляция. Пустые строки,
    заголовки, комментарии и значения не изменяются.
    """
    text = str(text or "")
    if not text:
        return text

    lines = text.splitlines(keepends=True)
    index = 0
    while index < len(lines):
        body, _ending = _split_line_ending(lines[index])
        clean = strip_comments(body).strip()
        header = parse_section_header(clean) if clean else None
        if header is None:
            index += 1
            continue

        end = index + 1
        while end < len(lines):
            candidate, _candidate_ending = _split_line_ending(lines[end])
            clean_candidate = strip_comments(candidate).strip()
            if (
                clean_candidate
                and parse_section_header(clean_candidate) is not None
            ):
                break
            end += 1

        _format_section_body(lines, index + 1, end)
        index = end

    return "".join(lines)


__all__ = ["format_ltx_indentation"]
