# -*- coding: utf-8 -*-
"""Общие helper-ы провайдеров подсказок."""

from __future__ import annotations

from sdk.ui.hints import SURFACE_RAW, SURFACE_RESOLVED

LTX_SURFACES = frozenset({SURFACE_RAW, SURFACE_RESOLVED})

DESCRIPTION_LOCAL_SECTION = "в этом файле"
DESCRIPTION_DELETED_SECTION = "удалена в DLTX"


def section_description(info, missing=""):
    """Описание секции: файл/строка, DLTX-удаление или локальная."""
    if info is None:
        return missing
    if info.is_deleted:
        return DESCRIPTION_DELETED_SECTION
    if info.path is not None:
        return "%s:%d" % (info.path.name, info.line or 0)
    return ""


def color_hex(rgba) -> str:
    """Строка цвета для описания подсказки: ``#RRGGBB``/``#AARRGGBB``."""
    r, g, b, a = rgba
    if a >= 255:
        return "#%02X%02X%02X" % (r, g, b)
    return "#%02X%02X%02X%02X" % (a, r, g, b)
