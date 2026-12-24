# -*- coding: utf-8 -*-
"""Контракт ``ctx.localization``: строковые таблицы игры и их правка."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional, Protocol

from sdk.contracts.forest import ForestRef
from sdk.contracts.models import ProjectOverlay
from sdk.features.localization.models import (
    LocalizationEntry,
    LocalizationSet,
    LocalizationTable,
)


class LocalizationLookup(Protocol):
    """Операции поиска по снимку таблицы строк.

    Реализация принадлежит ядру (``core.localization``); объект данных
    picklable и пригоден для передачи в процессный worker вместе с
    таблицей/снимком.
    """

    def translate(self, value) -> str:
        """Перевести ключ; отсутствующий ключ возвращается как есть."""

    def has(self, value) -> bool:
        """Есть ли ключ в таблице."""

    def entry(self, value) -> Optional[LocalizationEntry]:
        """Победившее объявление строки или ``None``."""


class LocalizationApi(Protocol):
    """Общий сервис локализации для платформы и модулей."""

    def version(self) -> int:
        """Версия правил загрузки/ключа кэша локализации (LOCALIZATION_VERSION)."""

    def load(
        self,
        forest: Optional[ForestRef] = None,
        *,
        config_dir: Optional[Path] = None,
        log: Optional[Callable[[str], None]] = None,
        overlay: Optional[ProjectOverlay] = None,
    ) -> LocalizationTable:
        """Загрузить таблицу строк выбранного языка с учётом overlay."""

    def signature(
        self,
        forest: Optional[ForestRef] = None,
        *,
        config_dir: Optional[Path] = None,
        overlay: Optional[ProjectOverlay] = None,
    ) -> str:
        """Подпись снимка локализации (язык, файлы, overlay)."""

    def build_index(
        self,
        table: Optional[LocalizationTable],
        signature: str = "",
    ) -> LocalizationSet:
        """Построить сортированный индекс ключей строковой таблицы."""

    def lookup(
        self,
        table: Optional[LocalizationTable],
    ) -> LocalizationLookup:
        """Вернуть picklable-операции поиска по таблице строк."""

    def index_text(self, index: Optional[LocalizationSet], key: str) -> str:
        """Текст записи индекса по точному ключу."""

    def index_entry(
        self,
        index: Optional[LocalizationSet],
        key: str,
    ) -> Optional[LocalizationEntry]:
        """Объявление записи индекса по точному ключу."""

    def index_prefix(
        self,
        index: Optional[LocalizationSet],
        prefix: str,
        limit: int = 100,
    ) -> tuple[str, ...]:
        """Ключи индекса по префиксу (с fallback без учёта регистра)."""

    def edit_localization_text(self, text: str, key: str, value: str):
        """Изменить ``<text>`` строки ``<string id="key">`` в XML."""

    def append_localization_strings(
        self,
        text: str,
        entries,
        *,
        newline: str = "\n",
        create_document: bool = False,
        allow_fragment_append: bool = False,
        multiline: bool = False,
    ):
        """Добавить строки в конец ``<string_table>``."""

    def localization_string_ids(self, text: str) -> tuple[str, ...]:
        """Идентификаторы всех объявлений ``<string id>`` в порядке файла."""


__all__ = ["LocalizationApi", "LocalizationLookup"]
