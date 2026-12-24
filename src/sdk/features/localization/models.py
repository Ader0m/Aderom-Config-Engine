# -*- coding: utf-8 -*-
"""DTO строковых таблиц локализации для модулей."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Optional, Tuple


@dataclass(frozen=True)
class LocalizationEntry:
    """Победившее объявление строки: откуда взят текст."""

    key: str
    text: str
    path: Optional[Path] = None
    line: int = 0
    raw_text: str = ""


@dataclass(frozen=True)
class LocalizationTable:
    """Итоговая таблица строк выбранного языка (с английским fallback)."""

    language: str
    configured_language: str = ""
    strings: Mapping[str, str] = field(default_factory=dict)
    files: Tuple[Path, ...] = ()
    signature: str = ""
    warnings: Tuple[str, ...] = ()
    entries: Mapping[str, LocalizationEntry] = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(
            self,
            "strings",
            MappingProxyType(
                {
                    str(key): str(value)
                    for key, value in (self.strings or {}).items()
                }
            ),
        )
        object.__setattr__(
            self,
            "entries",
            MappingProxyType(
                {
                    str(key): value
                    for key, value in (self.entries or {}).items()
                }
            ),
        )
        object.__setattr__(
            self,
            "files",
            tuple(
                Path(path) if path is not None else None
                for path in (self.files or ())
            ),
        )
        object.__setattr__(
            self,
            "warnings",
            tuple(str(item) for item in (self.warnings or ())),
        )

    def __reduce__(self):
        """Pickle-совместимость: MappingProxyType не сериализуется.

        Процессные worker'ы каталога получают снимок таблицы строк как
        обычные данные; восстанавливаем DTO через конструктор.
        """
        return (
            type(self),
            (
                self.language,
                self.configured_language,
                dict(self.strings),
                tuple(self.files),
                self.signature,
                tuple(self.warnings),
                dict(self.entries),
            ),
        )


@dataclass(frozen=True)
class LocalizationSet:
    """Сортированный индекс ключей локализации для подсказок/поиска."""

    keys: Tuple[str, ...] = ()
    lower_keys: Tuple[str, ...] = ()
    by_lower: Mapping[str, str] = field(default_factory=dict)
    strings: Mapping[str, str] = field(default_factory=dict)
    entries: Mapping[str, LocalizationEntry] = field(default_factory=dict)
    signature: str = ""

    def __post_init__(self):
        object.__setattr__(self, "keys", tuple(str(k) for k in self.keys))
        object.__setattr__(
            self,
            "lower_keys",
            tuple(str(k) for k in self.lower_keys),
        )
        object.__setattr__(
            self,
            "by_lower",
            MappingProxyType(
                {
                    str(key): str(value)
                    for key, value in (self.by_lower or {}).items()
                }
            ),
        )
        object.__setattr__(
            self,
            "strings",
            MappingProxyType(
                {
                    str(key): str(value)
                    for key, value in (self.strings or {}).items()
                }
            ),
        )
        object.__setattr__(
            self,
            "entries",
            MappingProxyType(
                {
                    str(key): value
                    for key, value in (self.entries or {}).items()
                }
            ),
        )

    def __reduce__(self):
        """Pickle-совместимость индекса локализации (MappingProxyType)."""
        return (
            type(self),
            (
                tuple(self.keys),
                tuple(self.lower_keys),
                dict(self.by_lower),
                dict(self.strings),
                dict(self.entries),
                self.signature,
            ),
        )


EMPTY_LOCALIZATION = LocalizationSet()

__all__ = [
    "EMPTY_LOCALIZATION",
    "LocalizationEntry",
    "LocalizationSet",
    "LocalizationTable",
]
