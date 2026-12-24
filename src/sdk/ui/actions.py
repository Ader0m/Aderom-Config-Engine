# -*- coding: utf-8 -*-
"""Общие DTO действий редактора над секцией под курсором."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EditorSectionActionContext:
    """Контекст секции редактора под курсором для модульных действий.

    ``tab_id`` — вкладка resolved-документа, ``section`` — имя секции
    под курсором, ``line_number`` — номер строки курсора (1-based),
    ``document_format`` — формат документа (``"ltx"``/``"xml"``).
    """

    tab_id: str
    section: str
    line_number: int = 0
    document_format: str = ""


__all__ = ["EditorSectionActionContext"]
