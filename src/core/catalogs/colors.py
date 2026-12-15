# -*- coding: utf-8 -*-
"""Каталог цветов ``configs/ui/color_defs.xml``.

Данные читаются с учётом overlay проекта и кэшируются по снимку леса,
подписи overlay и штампу файла. Модуль не знает о UI: он отдаёт
нормализованные ``(r, g, b, a)``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

from runtime_guard import heavy_operation

from core.cache.service import CacheService
from core.tools.cache import file_stamp
from core.tools.paths import path_key
from core.tools.fs import forest_config_dir, read_text_safe
from core.xml.text import iter_tag_attributes

COLORS_CATALOG_NAMESPACE = "catalog.colors"

Color = Tuple[int, int, int, int]

CATALOG_VERSION = "1"


@dataclass(frozen=True)
class ColorDef:
    name: str
    rgba: Color
    path: Optional[Path] = None
    line: int = 0


@dataclass(frozen=True)
class ColorSet:
    """Неизменяемый снимок цветов."""

    by_name: Mapping[str, ColorDef]
    entries: Tuple[ColorDef, ...]
    signature: str

    def get(self, name):
        return self.by_name.get(str(name or "").strip().lower())

    def rgba(self, name) -> Optional[Color]:
        item = self.get(name)
        return None if item is None else item.rgba

    def __len__(self):
        return len(self.entries)


EMPTY_COLORS = ColorSet(by_name={}, entries=(), signature="empty")


def _byte(value) -> int:
    try:
        return int(str(value).strip() or 0) & 0xFF
    except (TypeError, ValueError):
        return 0


def parse_color_definitions(text) -> Dict[str, Color]:
    """Разобрать ``color_defs.xml`` по правилам движка."""
    result: Dict[str, Color] = {}
    for attrs in iter_tag_attributes(text, "color"):
        name = str(attrs.get("name", "")).strip()
        if not name:
            continue
        result[name.lower()] = (
            _byte(attrs.get("r", 0)),
            _byte(attrs.get("g", 0)),
            _byte(attrs.get("b", 0)),
            _byte(attrs.get("a", 255)),
        )
    return result


def _overlay_files(overlay) -> dict:
    if not overlay:
        return {}
    source_files = getattr(overlay, "source_files", None)
    if source_files is None:
        source_files = overlay
    try:
        items = source_files.items()
    except AttributeError:
        return {}
    result = {}
    for path, text in items:
        try:
            result[path_key(path)] = (Path(path), str(text or ""))
        except (TypeError, ValueError, OSError):
            continue
    return result


def _overlay_text(overlay_files, path) -> Optional[str]:
    item = overlay_files.get(path_key(path))
    return None if item is None else item[1]


class ColorCatalog:
    """Ленивый кэш цветов по снимку проекта."""

    def __init__(self, cache_service=None):
        self._cache_service = cache_service or CacheService()

    @heavy_operation("ColorCatalog.load")
    def load(
        self,
        forest,
        overlay=None,
        config_dir=None,
    ) -> ColorSet:
        cfg = forest_config_dir(forest, config_dir)
        if cfg is None:
            return EMPTY_COLORS

        path = cfg / "ui" / "color_defs.xml"
        overlay_files = _overlay_files(overlay)
        overlay_text = _overlay_text(overlay_files, path)
        if overlay_text is not None:
            overlay_key = "overlay:%s" % hashlib.sha1(
                overlay_text.encode("utf-8", "replace")
            ).hexdigest()
        else:
            overlay_key = "file:%s" % file_stamp(path)
        snapshot_id = str(getattr(forest, "cache_id", "") or "")
        key = (
            CATALOG_VERSION,
            path_key(path),
            overlay_key,
        )

        def compute():
            if overlay_text is None:
                try:
                    text = read_text_safe(path)
                except Exception:
                    text = ""
            else:
                text = overlay_text
            colors = parse_color_definitions(text)
            entries = []
            for name, rgba in colors.items():
                entries.append(ColorDef(name=name, rgba=rgba, path=path))
            entries.sort(key=lambda item: item.name)
            return ColorSet(
                by_name={item.name: item for item in entries},
                entries=tuple(entries),
                signature=str((CATALOG_VERSION, snapshot_id) + key[1:]),
            )

        return self._cache_service.get_or_compute(
            COLORS_CATALOG_NAMESPACE,
            key,
            compute,
            deps=(path,),
            snapshot_id=snapshot_id,
        )

    def clear(self):
        self._cache_service.clear_namespace(COLORS_CATALOG_NAMESPACE)
