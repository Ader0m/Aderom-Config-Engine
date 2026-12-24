# -*- coding: utf-8 -*-
"""Порт графических примитивов: DDS-текстуры.

Единственный вход ядра к декодеру ``core.graphics.dds``: DTO/ошибка,
чтение заголовка/региона и top-level picklable worker для ``process_map``.
"""

from __future__ import annotations

from pathlib import Path

from core.graphics.dds import (
    DdsError,
    DdsInfo,
    TextureRegion,
    read_dds_info,
    read_dds_region,
)


def decode_region_worker(path, x, y, width, height):
    """Top-level worker ``process_map``: декодировать DDS-регион.

    Не зависит от live-сервисов и годится для передачи в дочерний
    процесс; аргументы и результат — pickle-совместимые данные.
    """
    region = read_dds_region(
        Path(path),
        int(x),
        int(y),
        int(width),
        int(height),
    )
    return (
        int(region.width),
        int(region.height),
        bytes(region.rgba),
    )


__all__ = [
    "DdsError",
    "DdsInfo",
    "TextureRegion",
    "decode_region_worker",
    "read_dds_info",
    "read_dds_region",
]
