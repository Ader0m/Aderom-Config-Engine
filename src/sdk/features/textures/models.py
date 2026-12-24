# -*- coding: utf-8 -*-
"""Текстуры: DTO региона/информации DDS без зависимости от Qt."""

from __future__ import annotations

from dataclasses import dataclass


class TextureError(RuntimeError):
    """Ошибка декодирования/чтения текстуры."""


@dataclass(frozen=True)
class TextureRegion:
    """Прямоугольник DDS в формате RGBA (4 байта на пиксель)."""

    width: int
    height: int
    rgba: bytes = b""


@dataclass(frozen=True)
class TextureInfo:
    """Заголовок DDS без декодирования пикселей."""

    width: int
    height: int
    format: str
    bit_count: int = 0
    pitch: int = 0
    masks: tuple[int, int, int, int] = (0, 0, 0, 0)


__all__ = [
    "TextureError",
    "TextureInfo",
    "TextureRegion",
]
