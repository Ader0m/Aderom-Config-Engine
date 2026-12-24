# -*- coding: utf-8 -*-
"""DTO файловой системы VFS/ассетов."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ForestFile:
    """Файл дерева VFS и его игровой относительный путь."""

    path: Path
    relative_path: str = ""


__all__ = ["ForestFile"]
