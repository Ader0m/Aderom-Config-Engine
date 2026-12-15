# -*- coding: utf-8 -*-
"""Каталоги данных и локализация ядра."""

from __future__ import annotations

from core.cache.service import CacheService
from core.tools.fs import forest_config_dir
from core.catalogs import (
    ColorCatalog,
    IncludeCatalog,
    LocalizationIndex,
    SectionCatalog,
)


class DataServices:
    """Цвета, секции, include-пути и локализация."""

    def __init__(
        self,
        localization,
        localization_index=None,
        colors=None,
        sections=None,
        includes=None,
        cache_service=None,
    ):
        shared_cache = cache_service or CacheService()
        self._cache_service = shared_cache
        self.localization = localization
        self.localization_index = localization_index or LocalizationIndex(
            cache_service=shared_cache,
        )
        self.colors = colors or ColorCatalog(cache_service=shared_cache)
        self.sections = sections or SectionCatalog(cache_service=shared_cache)
        self.includes = includes or IncludeCatalog(cache_service=shared_cache)

    def color_definitions(self, forest, overlay=None, config_dir=None):
        """Цвета ``%c[name]`` как ``{name: (r, g, b, a)}``."""
        value = self.colors.load(
            forest,
            overlay=overlay,
            config_dir=config_dir,
        )
        return {item.name: item.rgba for item in value.entries}

    def color_set(self, forest, overlay=None, config_dir=None):
        return self.colors.load(
            forest,
            overlay=overlay,
            config_dir=config_dir,
        )

    def section_set(self, forest, overlay=None, deadline=None):
        return self.sections.build(
            forest,
            overlay=overlay,
            deadline=deadline,
        )

    def include_set(self, forest, overlay=None):
        return self.includes.load(forest, overlay=overlay)

    def localization_set(self, forest, overlay=None, log=None):
        table = self.localization.load(
            forest,
            config_dir=forest_config_dir(forest),
            overlay=overlay,
            log=log,
        )
        return self.localization_index.build(table)

    def clear_memory(self):
        """Очистить память каталогов и таблицы локализации."""
        self.localization.clear_memory()
        for catalog in (
            self.colors,
            self.sections,
            self.includes,
            self.localization_index,
        ):
            catalog.clear()


__all__ = ["DataServices"]
