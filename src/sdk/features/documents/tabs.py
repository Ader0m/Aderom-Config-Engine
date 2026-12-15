# -*- coding: utf-8 -*-
"""Единая фабрика идентификаторов вкладок документов.

Алгоритм один для LTX/XML resolved-документов, сырых вкладок и
дочерних вкладок модулей (карточек): модули не копируют форматирование
``tab_id`` локально.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional


def normalize_document_format(root_path=None, document_format=None) -> str:
    """Формат resolved-документа: ``xml`` или ``ltx``.

    Явный формат ``xml`` имеет приоритет; иначе XML определяется по
    расширению пути. Пустой/неизвестный формат соответствует ``ltx``.
    """
    explicit = str(document_format or "").strip().lower()
    if explicit == "xml":
        return "xml"
    if root_path is not None:
        try:
            suffix = Path(str(root_path)).suffix.lower()
        except (TypeError, ValueError):
            suffix = ""
        if suffix == ".xml":
            return "xml"
    return "ltx"


def make_tab_id(
    kind: str,
    key: str,
    *,
    document_format: Optional[str] = None,
    parent: Optional[str] = None,
) -> str:
    """Вернуть канонический ``tab_id``.

    - ``kind="resolved"`` — resolved-документ LTX/XML; префикс зависит от
      формата (``base.resolved:`` / ``base.resolved_xml:``);
    - ``kind="raw"`` — сырая вкладка базового модуля;
    - ``parent`` задан — дочерняя вкладка модуля (карточка):
      ``<parent>#<kind>:<key>``;
    - иначе — namespace-вкладка модуля ``<kind>:<key>``.
    """
    kind = str(kind or "").strip()
    key = str(key or "")
    if parent:
        return "%s#%s:%s" % (
            str(parent),
            kind,
            key.strip().lower(),
        )
    if kind == "resolved":
        fmt = normalize_document_format(key, document_format)
        namespace = "base.resolved_xml" if fmt == "xml" else "base.resolved"
        return "%s:%s" % (namespace, key)
    if kind == "raw":
        return "base.raw:%s" % key
    return "%s:%s" % (kind, key)
