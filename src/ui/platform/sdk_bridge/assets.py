# -*- coding: utf-8 -*-
"""AssetsApiAdapter: VFS/ассеты поверх сервиса дерева ядра."""

from __future__ import annotations

from pathlib import Path

from sdk.contracts.forest import unwrap_forest
from sdk.features.assets.models import ForestFile

from .common import _SDK_API_MARKER


class AssetsApiAdapter:
    """Реализация :class:`sdk.features.assets.AssetsApi`."""

    _sdk_api_kind = "assets"

    def __init__(self, provider):
        self._provider = provider

    @classmethod
    def wrap(cls, provider):
        if getattr(provider, _SDK_API_MARKER, None) == cls._sdk_api_kind:
            return provider
        return cls(provider)

    def _require_provider(self):
        if self._provider is None:
            raise RuntimeError("Сервис VFS/ассетов недоступен платформе")
        return self._provider

    def resolve_asset_path(self, scan_dir, kind, raw_ref):
        raw = self._require_provider().resolve_asset_path(
            scan_dir,
            kind,
            raw_ref,
        )
        return Path(raw) if raw is not None else None

    def file_exists(self, path):
        return bool(self._require_provider().file_exists(path))

    def safe_filename_component(
        self,
        value,
        fallback="",
        *,
        allow_spaces=False,
    ):
        return self._require_provider().safe_filename_component(
            value,
            fallback,
            allow_spaces=allow_spaces,
        )

    def forest_files(self, forest):
        raw_files = self._require_provider().forest_files(
            unwrap_forest(forest),
        )
        result = []
        for item in raw_files or ():
            if isinstance(item, ForestFile):
                result.append(item)
                continue
            path, relative_path = item
            result.append(
                ForestFile(
                    path=Path(path),
                    relative_path=str(relative_path or ""),
                )
            )
        return tuple(result)


__all__ = ["AssetsApiAdapter"]
