# -*- coding: utf-8 -*-
"""Контракт ``ctx.textures``: декодирование DDS-регионов и информации."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Protocol

from sdk.features.textures.models import TextureInfo, TextureRegion


class TextureApi(Protocol):
    """Текстуры без Qt: регион RGBA и заголовок DDS."""

    def read_region(
        self,
        path: Path,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> TextureRegion:
        """Декодировать прямоугольник DDS в RGBA.

        Координаты и размеры — в пикселях. Ошибки чтения/формата
        поднимаются как :class:`TextureError`.
        """

    def read_info(self, path: Path) -> TextureInfo:
        """Прочитать заголовок DDS без декодирования пикселей."""

    def decode_region_worker(self) -> Callable:
        """Вернуть top-level picklable callable декодирования DDS-региона.

        Worker вызывается с ``(path, x, y, width, height)`` и возвращает
        pickle-совместимый кортеж ``(width, height, rgba)``; не хранит
        live-сервисов и пригоден для аргументов ``ctx.tasks.process_map``.
        Это top-level функция ядра без импорта SDK; ошибки декодирования в
        дочернем процессе обрабатывает вызывающая сторона worker'а.
        Ошибки ``read_region``/``read_info`` поднимаются как
        :class:`TextureError`.
        """


__all__ = ["TextureApi"]
