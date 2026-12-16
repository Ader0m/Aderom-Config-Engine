# -*- coding: utf-8 -*-
"""Документные DTO SDK: текст, resolved-документы, XML-резолв."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Protocol, Sequence


class LineSource(Protocol):
    """Владелец строки итогового текста (см. core.models.LineSource)."""

    kind: str
    display: str
    path: Optional[Path]
    line: int
    open_raw: bool

@dataclass(frozen=True)
class EffectiveText:
    """Итоговый текст документа с учётом черновика проекта.

    ``has_draft`` различает отсутствие черновика (``False``) и
    существующий пустой черновик (``True`` при ``text == ""``).
    ``exists`` ложно, когда нет ни черновика, ни файла на диске.
    """

    text: str
    has_draft: bool = False
    exists: bool = True


@dataclass(frozen=True)
class EffectiveBytes:
    """Итоговые байты ресурса с учётом двоичного черновика проекта.

    ``has_draft`` различает отсутствие черновика (``False``) и
    существующий пустой черновик (``True`` при ``data == b""``).
    ``exists`` ложно, когда нет ни черновика, ни файла на диске.
    """

    data: bytes
    has_draft: bool = False
    exists: bool = True


@dataclass(frozen=True)
class FileView:
    """Представление файла для проекта (например, для предпросмотра).

    ``text`` — итоговый человекочитаемый вид. Для ``.ogg`` это
    комментарий движка; для текстовых форматов — обычный текст.
    ``label`` и ``details`` показываются в панели предпросмотра и не
    влияют на сам патч.
    """

    text: str
    label: str = ""
    details: tuple[str, ...] = field(default_factory=tuple)

@dataclass(frozen=True)
class XmlResolveResult:
    """Результат XML-резолва (include-сборка + DXML)."""

    text: str
    virtual_name: str
    dxml_applied: bool = False
    notes: tuple[str, ...] = field(default_factory=tuple)
    line_sources: tuple[LineSource, ...] = field(default_factory=tuple)

@dataclass(frozen=True)
class ResolvedDraftInfo:
    """Черновик resolved-файла активного проекта."""

    text: str
    saved_text: str = ""
    original_text: str = ""
    line_sources: tuple = field(default_factory=tuple)

    @property
    def is_dirty(self) -> bool:
        return self.text != self.saved_text

@dataclass(frozen=True)
class ResolvedLineEdit:
    """Точечная правка одной строки resolved-файла."""

    action: str          # replace | insert | delete
    line_number: int
    text: str = ""


@dataclass(frozen=True)
class ResolvedFieldEdit:
    """Одна правка поля в атомарном пакете resolved-документа.

    ``action`` — ``"set"`` (заменить существующее поле или добавить
    отсутствующее) или ``"delete"`` (удалить поле). Поле ``(section,
    key)`` может встречаться в одном пакете только один раз.
    """

    section: str
    key: str
    action: str = "set"
    value: str = ""


class ResolvedEditsHandle(Protocol):
    """Handle фоновой пакетной правки resolved-документа."""

    def cancel(self) -> None:
        """Кооперативно отменить пакетную правку."""

@dataclass(frozen=True)
class ResolvedDocumentChange:
    """Событие изменения живого resolved-документа.

    ``sections`` — секции, которых коснулась правка. Пустой кортеж
    означает «неизвестно, обновите интересующую секцию».
    """

    tab_id: str
    revision: int
    sections: tuple[str, ...] = field(default_factory=tuple)
    full: bool = False
    focus_line: int = 0
