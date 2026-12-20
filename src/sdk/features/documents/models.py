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
class ResolvedSectionValue:
    """Эффективное значение секции resolved-LTX с происхождением.

    ``source_section`` — секция, объявившая победившее значение.
    ``parent`` — непосредственный родитель, через которого значение пришло
    (пусто для локального значения без одноимённого ключа у родителей).
    ``chain`` — упорядоченная цепочка секций-объявителей из каскада
    наследования (несколько родителей перезаписывают друг друга по порядку).
    """

    key: str
    value: str = ""
    source_section: str = ""
    parent: str = ""
    chain: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ResolvedSection:
    """Разрешённая секция: упорядоченные родители и эффективные значения."""

    name: str
    parents: tuple[str, ...] = field(default_factory=tuple)
    values: tuple[ResolvedSectionValue, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ResolvedLtxResult:
    """Результат ``assemble_resolved``: текст, источники и секции.

    Итерируется как прежняя пара ``(text, line_sources)``; структура секций
    доступна в ``sections`` (ADR-67, SDK 0.28.0).
    """

    text: str = ""
    line_sources: tuple = field(default_factory=tuple)
    sections: tuple[ResolvedSection, ...] = field(default_factory=tuple)

    def __iter__(self):
        yield self.text
        yield self.line_sources

    def __len__(self):
        return 2

    def __getitem__(self, index):
        return (self.text, self.line_sources)[index]

    def section(self, name: str) -> Optional[ResolvedSection]:
        """Найти разрешённую секцию по имени без учёта регистра."""
        wanted = str(name or "").strip().lower()
        for section in self.sections:
            if str(section.name).lower() == wanted:
                return section
        return None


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
