# -*- coding: utf-8 -*-
"""Порт локализации: таблицы, сервис и индекс."""

from core.localization import (
    LOCALIZATION_VERSION,
    LocalizationEntry,
    LocalizationService,
    LocalizationTable,
    append_localization_strings,
    edit_localization_text,
    localization_string_ids,
    lookup_table,
)
from core.catalogs.localization import (
    LocalizationIndex,
    index_entry,
    index_prefix,
    index_text,
)

__all__ = [
    "LOCALIZATION_VERSION",
    "LocalizationEntry",
    "LocalizationIndex",
    "LocalizationService",
    "LocalizationTable",
    "append_localization_strings",
    "edit_localization_text",
    "index_entry",
    "index_prefix",
    "index_text",
    "localization_string_ids",
    "lookup_table",
]
