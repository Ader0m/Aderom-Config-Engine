# -*- coding: utf-8 -*-
"""Доменный пакет модуля ``item_browser`` (только SDK-сервисы)."""

from .catalog import (
    DEFAULT_ICON_TEXTURE,
    GRID_SIZE,
    ITEM_CATALOG_NAMESPACE,
    ITEM_CATALOG_TEXT_NAMESPACE,
    ITEM_CATALOG_VERSION,
    ItemCatalogService,
)
from .creation import (
    creation_paths,
    parent_fields,
    plan_item_creation,
    project_tag,
)
from .icons import (
    ICON_CACHE_VERSION,
    ITEM_ICON_BUNDLE_NAMESPACE,
    ITEM_ICON_REGION_NAMESPACE,
    ItemIconService,
)
from .scope_variants import (
    build_weapon_scope_groups,
    build_weapon_scope_model,
    build_weapon_scope_variant,
)
from .service import ItemDomainService
from .text_edit import (
    item_text_edit_path,
    normalize_text_field,
    plan_item_text_edit,
    source_text,
    text_source,
)

__all__ = [
    "ItemDomainService",
    "DEFAULT_ICON_TEXTURE",
    "GRID_SIZE",
    "ITEM_CATALOG_NAMESPACE",
    "ITEM_CATALOG_TEXT_NAMESPACE",
    "ITEM_CATALOG_VERSION",
    "ItemCatalogService",
    "ICON_CACHE_VERSION",
    "ITEM_ICON_BUNDLE_NAMESPACE",
    "ITEM_ICON_REGION_NAMESPACE",
    "ItemIconService",
    "creation_paths",
    "parent_fields",
    "plan_item_creation",
    "project_tag",
    "build_weapon_scope_groups",
    "build_weapon_scope_model",
    "build_weapon_scope_variant",
    "item_text_edit_path",
    "normalize_text_field",
    "plan_item_text_edit",
    "source_text",
    "text_source",
]
