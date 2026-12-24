# -*- coding: utf-8 -*-
"""Проектные ключи для правки текста существующего предмета.

Доменные правила принадлежат модулю ``item_browser``; наружу отдаётся
готовый план для записи через ``ctx.documents``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from sdk.features.items.models import (
    ItemEntry,
    ItemTextEditPlan,
    ItemTextFieldEdit,
)

from .creation import creation_paths, plan_item_creation


TEXT_FIELDS = ("name", "description")


def normalize_text_field(field) -> str:
    """Привести имя поля карточки к доменному значению."""
    value = str(field or "").strip().lower()
    if value not in TEXT_FIELDS:
        raise ValueError("Неизвестное поле текста предмета: %s" % field)
    return value


def text_source(entry: ItemEntry, field: str):
    """Вернуть ``(LocalizationEntry, текст-запасной)`` для поля."""
    field = normalize_text_field(field)
    if field == "name":
        return entry.name_source, entry.name_text
    return entry.description_source, entry.description_text


def source_text(source, fallback="") -> str:
    """Исходный ``<text>`` с ``\\n`` и ``%c[...]``."""
    if source is not None:
        raw = str(source.raw_text or "")
        if raw:
            return raw
        text = str(source.text or "")
        if text:
            return text
    return str(fallback or "")


def project_text_dir(source_path) -> Path:
    """Каталог ``text/<lang>`` для нового файла локализации."""
    parts = Path(source_path).parts
    for index in range(len(parts) - 2, -1, -1):
        if parts[index].lower() == "text":
            return Path(*parts[: index + 2])
    return Path(source_path).parent


def unique_project_xml_path(path, *, assets) -> Path:
    """Не занимать уже существующий файл VFS чужим XML-патчем."""
    path = Path(path)
    if not assets.file_exists(path):
        return path

    index = 2
    while True:
        candidate = path.with_name(
            "%s_%d%s" % (path.stem, index, path.suffix)
        )
        if not assets.file_exists(candidate):
            return candidate
        index += 1


def item_text_edit_path(
    entry: ItemEntry,
    field: str,
    project_name: str,
    scan_dir,
    *,
    assets,
) -> Optional[Path]:
    """Путь project-XML для правки имени/описания предмета."""
    source, _fallback = text_source(entry, field)
    if source is None or source.path is None:
        return None
    if not str(source.key or "").strip():
        return None

    _item_path, project_xml = creation_paths(
        scan_dir,
        project_name,
        assets,
    )
    if project_xml is None:
        return None

    # Язык берём из исходной строки, имя файла — из правил проекта.
    return unique_project_xml_path(
        project_text_dir(source.path) / Path(project_xml).name,
        assets=assets,
    )


def plan_item_text_edit(
    entry: ItemEntry,
    field: str,
    value: str,
    project_name: str,
    xml_path: Path,
    xml_text: str,
    *,
    localization,
    assets,
) -> ItemTextEditPlan:
    """Построить project-XML и правки полей LTX для текста предмета."""
    field = normalize_text_field(field)
    source, _fallback = text_source(entry, field)
    if source is None or source.path is None:
        raise ValueError("У предмета нет ключа локализации.")

    name_value = source_text(entry.name_source, entry.name_text)
    description_value = source_text(
        entry.description_source,
        entry.description_text,
    )
    if field == "name":
        name_value = str(value or "")
    else:
        description_value = str(value or "")

    # Из плана нужны только новые ключи и каркас XML: секция уже
    # существует, поэтому проверка известных секций не применяется.
    plan = plan_item_creation(
        "",
        str(xml_text or ""),
        (),
        entry.section,
        None,
        (),
        project_name,
        localization=localization,
        assets=assets,
    )

    updated = localization.edit_localization_text(
        plan.xml_text,
        plan.name_key,
        name_value,
    )
    if updated is not None:
        updated = localization.edit_localization_text(
            updated,
            plan.description_key,
            description_value,
        )
    if updated is None:
        raise ValueError(
            "Не удалось записать проектные ключи в %s." % Path(xml_path).name
        )

    if field == "name":
        old_name_key = str(
            entry.name_key
            or (entry.name_source.key if entry.name_source else "")
            or ""
        )
        edits = [ItemTextFieldEdit("inv_name", plan.name_key)]
        short_key = str(entry.field("inv_name_short") or "").strip()
        if short_key and short_key.lower() == old_name_key.lower():
            edits.append(
                ItemTextFieldEdit("inv_name_short", plan.name_key)
            )
    else:
        edits = [ItemTextFieldEdit("description", plan.description_key)]

    return ItemTextEditPlan(
        xml_path=Path(xml_path),
        xml_text=updated,
        field_edits=tuple(edits),
    )


__all__ = [
    "normalize_text_field",
    "text_source",
    "source_text",
    "project_text_dir",
    "unique_project_xml_path",
    "item_text_edit_path",
    "plan_item_text_edit",
]
