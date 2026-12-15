# -*- coding: utf-8 -*-
"""Порт локализации: таблицы, сервис и индекс."""

from core.catalogs.localization import LocalizationIndex
from core.localization import (
    LOCALIZATION_VERSION,
    LocalizationEntry,
    LocalizationService,
    LocalizationTable,
    append_localization_strings,
    edit_localization_text,
    localization_string_ids,
)

__all__ = [
    "LOCALIZATION_VERSION",
    "LocalizationEntry",
    "LocalizationIndex",
    "LocalizationService",
    "LocalizationTable",
    "append_localization_strings",
    "edit_localization_text",
    "localization_string_ids",
]
