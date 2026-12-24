# -*- coding: utf-8 -*-
"""DTO зависимостей кэша для ``ctx.cache``."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sdk.contracts.forest import ForestRef
from sdk.contracts.models import ProjectOverlay


@dataclass(frozen=True)
class CacheDeps:
    """Зависимости записи кэша, отпечаток которых считает платформа.

    ``paths`` — файлы, чья метка (mtime/size/ctime) входит в отпечаток;
    ``forest`` + ``subtree_root`` — подпись дерева include/DLTX от корня;
    ``overlay`` — ревизия overlay проекта; ``values`` — дополнительные
    логические значения (например, подпись локализации или текст).
    """

    paths: tuple = ()
    values: tuple = ()
    forest: Optional[ForestRef] = None
    subtree_root: Optional[Path] = None
    overlay: Optional[ProjectOverlay] = None


__all__ = ["CacheDeps"]
