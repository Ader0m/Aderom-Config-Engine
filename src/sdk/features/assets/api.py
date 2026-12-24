# -*- coding: utf-8 -*-
"""Контракт ``ctx.assets``: VFS, ассеты и относительные пути леса."""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Protocol

from sdk.contracts.forest import ForestRef
from sdk.features.assets.models import ForestFile


class AssetsApi(Protocol):
    """Общие операции VFS/ассетов для модулей.

    Сервис даёт только разрешение ассетов и метаданные/пути леса.
    Эффективные пользовательские текстовые и двоичные данные модуль
    читает каноническими входами ``ctx.documents.read_effective_text`` /
    ``ctx.documents.read_effective_bytes`` (ADR-54), а не через ``ctx.assets``.
    """

    def resolve_asset_path(
        self,
        scan_dir: Optional[Path],
        kind: str,
        raw_ref,
    ) -> Optional[Path]:
        """Найти VFS-файл ассета.

        ``kind`` — ``"texture"`` (``.dds``) или ``"mesh"`` (``.ogf``);
        ``raw_ref`` — путь из поля LTX. Возвращает ``None``, если файл не
        найден.
        """

    def file_exists(self, path: Path) -> bool:
        """Проверить, что путь указывает на существующий файл.

        Модуль не обращается к файловой системе напрямую: проверку
        выполняет платформенный сервис VFS/ассетов.
        """

    def safe_filename_component(
        self,
        value,
        fallback: str = "",
        *,
        allow_spaces: bool = False,
    ) -> str:
        """Безопасный компонент имени файла/тега."""

    def forest_files(self, forest: ForestRef) -> tuple[ForestFile, ...]:
        """Файлы леса VFS с их относительными игровыми путями.

        Соответствует ``ForestRef.files`` (без XML-списка); относительный
        путь вычисляется тем же каноническим способом, что и
        ``forest.rel_paths`` (с fallback на ``scan_dir``/имя файла).
        """


__all__ = ["AssetsApi"]
