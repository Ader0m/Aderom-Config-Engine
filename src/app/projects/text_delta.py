# -*- coding: utf-8 -*-
"""Простая текстовая дельта черновика: неизменяемая база + правки строк.

Модель намеренно узкая: это не система версий и не git-подобный pack.
Дельта — упорядоченный список замен диапазонов строк базы:

    {"start": int, "end": int, "text": str}

``start``/``end`` — полуинтервал строк базы (0-based), ``text`` —
точный текст замены с сохранением переводов строк. Применение правок —
единственный канонический способ материализовать полный текст.
"""

from __future__ import annotations

import difflib
import time
from typing import List, Tuple

TEXT_DELTA_VERSION = 1

# difflib на огромной середине ведёт себя плохо; если изменено больше
# этого числа строк, дешевле сохранить одну замену всего среднего блока.
_MAX_DIFF_MIDDLE_LINES = 20_000
_YIELD_EVERY = 8192


def _split_lines(text) -> List[str]:
    value = str(text or "")
    if not value:
        return []
    return value.splitlines(keepends=True)


def compute_line_edits(base_text, current_text) -> Tuple[dict, ...]:
    """Вернуть минимальные (для линейного префикса/суффикса) правки строк.

    Результат детерминирован и точен байт-в-байт: применение к ``base_text``
    даёт ровно ``current_text`` (включая CRLF/отсутствие финального
    перевода строки).
    """
    old_text = str(base_text or "")
    new_text = str(current_text or "")
    if old_text == new_text:
        return ()

    old_lines = _split_lines(old_text)
    new_lines = _split_lines(new_text)

    limit = min(len(old_lines), len(new_lines))
    prefix = 0
    while prefix < limit and old_lines[prefix] == new_lines[prefix]:
        prefix += 1
        if prefix % _YIELD_EVERY == 0:
            time.sleep(0)

    suffix = 0
    max_suffix = limit - prefix
    while (
        suffix < max_suffix
        and old_lines[-1 - suffix] == new_lines[-1 - suffix]
    ):
        suffix += 1
        if suffix % _YIELD_EVERY == 0:
            time.sleep(0)

    old_end = len(old_lines) - suffix if suffix else len(old_lines)
    new_end = len(new_lines) - suffix if suffix else len(new_lines)
    middle_old = old_lines[prefix:old_end]
    middle_new = new_lines[prefix:new_end]
    if not middle_old and not middle_new:
        return ()

    if max(len(middle_old), len(middle_new)) > _MAX_DIFF_MIDDLE_LINES:
        return (
            {
                "start": int(prefix),
                "end": int(old_end),
                "text": "".join(middle_new),
            },
        )

    matcher = difflib.SequenceMatcher(
        None,
        middle_old,
        middle_new,
        autojunk=False,
    )
    edits: List[dict] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        start = prefix + int(i1)
        end = prefix + int(i2)
        text = "".join(middle_new[j1:j2])
        if edits and int(edits[-1]["end"]) == start:
            edits[-1]["text"] = str(edits[-1]["text"]) + text
            edits[-1]["end"] = end
        else:
            edits.append({"start": start, "end": end, "text": text})
    return tuple(edits)


def validate_line_edits(edits) -> Tuple[dict, ...]:
    """Проверить структуру и упорядоченность правок."""
    result = []
    previous_end = 0
    for item in edits or ():
        if not isinstance(item, dict):
            raise ValueError("Текстовая дельта: правка должна быть объектом")
        try:
            start = int(item.get("start"))
            end = int(item.get("end"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Текстовая дельта: плохие границы правки") from exc
        if start < 0 or end < start or start < previous_end:
            raise ValueError("Текстовая дельта: некорректный диапазон")
        text = item.get("text")
        if text is None:
            text = ""
        if not isinstance(text, str):
            raise ValueError("Текстовая дельта: текст правки не строка")
        result.append({"start": start, "end": end, "text": text})
        previous_end = end
    return tuple(result)


def apply_line_edits(base_text, edits) -> str:
    """Материализовать полный текст из базы и правок."""
    base = str(base_text or "")
    items = validate_line_edits(edits)
    if not items:
        return base
    base_lines = _split_lines(base)
    out: List[str] = []
    cursor = 0
    for item in items:
        start = item["start"]
        end = item["end"]
        if end > len(base_lines):
            raise ValueError("Текстовая дельта: правка вне базы")
        out.extend(base_lines[cursor:start])
        if item["text"]:
            out.append(item["text"])
        cursor = end
    out.extend(base_lines[cursor:])
    return "".join(out)


def serialize_line_edits(edits) -> dict:
    items = validate_line_edits(edits)
    return {
        "version": TEXT_DELTA_VERSION,
        "edits": [
            {"start": item["start"], "end": item["end"], "text": item["text"]}
            for item in items
        ],
    }


def deserialize_line_edits(value) -> Tuple[dict, ...]:
    if not isinstance(value, dict):
        raise ValueError("Текстовая дельта: ожидался объект")
    if int(value.get("version") or 0) != TEXT_DELTA_VERSION:
        raise ValueError("Текстовая дельта: неизвестная версия")
    return validate_line_edits(value.get("edits") or ())


def edits_equal(left, right) -> bool:
    return validate_line_edits(left) == validate_line_edits(right)


def delta_is_empty(edits) -> bool:
    return not any(
        int(item.get("start", 0)) != int(item.get("end", 0))
        or bool(str(item.get("text", "")))
        for item in (edits or ())
    )


__all__ = [
    "TEXT_DELTA_VERSION",
    "apply_line_edits",
    "compute_line_edits",
    "delta_is_empty",
    "deserialize_line_edits",
    "edits_equal",
    "serialize_line_edits",
    "validate_line_edits",
]
