# -*- coding: utf-8 -*-
"""TextureApiAdapter: data-only boundary for ``sdk.features.textures``.

Канонический публичный контракт — SDK-типы :mod:`sdk.features.textures`
(``TextureApi``/``TextureRegion``/``TextureInfo``/``TextureError``).
Декодирование принадлежит порту ``core.api.graphics``/``core.graphics.dds``;
адаптер только переводит core-DTO в SDK-DTO и ошибки — в ``TextureError``.
"""

from __future__ import annotations

from pathlib import Path

from sdk.contracts.heavy import heavy_operation
from sdk.features.textures.models import (
    TextureError,
    TextureInfo,
    TextureRegion,
)

from .common import _SDK_API_MARKER


def _to_region(raw) -> TextureRegion:
    return TextureRegion(
        width=int(raw.width),
        height=int(raw.height),
        rgba=bytes(raw.rgba),
    )


def _to_info(raw) -> TextureInfo:
    return TextureInfo(
        width=int(raw.width),
        height=int(raw.height),
        format=str(raw.format),
        bit_count=int(raw.bit_count),
        pitch=int(raw.pitch),
        masks=tuple(int(item) for item in raw.masks),
    )


class TextureApiAdapter:
    """Реализация :class:`sdk.features.textures.TextureApi`."""

    _sdk_api_kind = "textures"

    def __init__(self, provider):
        self._provider = provider

    @classmethod
    def wrap(cls, provider):
        if getattr(provider, _SDK_API_MARKER, None) == cls._sdk_api_kind:
            return provider
        return cls(provider)

    def _require_provider(self):
        if self._provider is None:
            raise TextureError("Сервис текстур недоступен платформе")
        return self._provider

    def _call(self, operation):
        """Единая трансляция ошибок провайдера в :class:`TextureError`."""
        try:
            return operation(self._require_provider())
        except TextureError:
            raise
        except Exception as exc:
            raise TextureError(str(exc)) from exc

    @heavy_operation("TextureApi.read_region")
    def read_region(self, path, x, y, width, height):
        raw = self._call(
            lambda provider: provider.read_dds_region(
                Path(path),
                int(x),
                int(y),
                int(width),
                int(height),
            )
        )
        return _to_region(raw)

    @heavy_operation("TextureApi.read_info")
    def read_info(self, path):
        raw = self._call(
            lambda provider: provider.read_dds_info(Path(path))
        )
        return _to_info(raw)

    def decode_region_worker(self):
        return self._call(lambda provider: provider.decode_region_worker)


__all__ = ["TextureApiAdapter"]
