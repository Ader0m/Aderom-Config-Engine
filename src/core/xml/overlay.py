# -*- coding: utf-8 -*-
"""Проекция ``ProjectOverlay`` на XML-часть для XML-резолвера."""

from __future__ import annotations

from pathlib import Path


def xml_overlay_scope(overlay):
    """Оставить в overlay только XML-черновики.

    Возвращает ``ProjectOverlay``-проекцию с канонической подписью либо
    ``None``, если XML-правок нет. LTX-тексты в XML-кэш не входят.
    """
    if overlay is None:
        return None
    source_files = {
        Path(path): str(text or "")
        for path, text in overlay.source_files.items()
        if Path(path).suffix.lower() == ".xml"
    }
    new_files = frozenset(
        Path(path)
        for path in (overlay.new_files or ())
        if Path(path).suffix.lower() == ".xml"
    )
    if not source_files and not new_files:
        return None
    if (
        len(source_files) == len(overlay.source_files)
        and new_files == overlay.new_files
        and not overlay.resolved_edits
        and not overlay.asset_files
        and not overlay.new_assets
    ):
        return overlay
    return overlay.scoped(
        source_files=source_files,
        resolved_edits={},
        new_files=new_files,
        asset_files={},
        new_assets=frozenset(),
    )


__all__ = ["xml_overlay_scope"]
