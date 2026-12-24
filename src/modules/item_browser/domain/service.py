# -*- coding: utf-8 -*-
"""Доменный сервис предметов, принадлежащий модулю ``item_browser``."""

from __future__ import annotations

from sdk.features.documents import section_block
from sdk.features.items.models import ItemIcon

from .catalog import ItemCatalogService
from .creation import (
    creation_paths,
    parent_fields,
    plan_item_creation,
    project_tag,
)
from .icons import ItemIconService
from .scope_variants import (
    build_weapon_scope_variant as build_scope_variant,
)
from .text_edit import (
    item_text_edit_path as plan_item_text_edit_path,
    plan_item_text_edit as build_item_text_edit_plan,
)


class ItemDomainService:
    """Каталог, иконки, локализация и создание предметов через SDK/ctx."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.cache = ctx.cache
        self.assets = ctx.assets
        self.localization = ctx.localization
        self.documents = ctx.documents
        self.services = ctx.services
        self.tasks = ctx.tasks
        self.textures = ctx.textures
        self.paths = ctx.paths
        self.ui = ctx.ui
        self.catalog = ItemCatalogService(ctx)
        self.icons = ItemIconService(ctx)

    # -------------------------------------------------- каталог
    def item_catalog_root(self, forest):
        return self.catalog.find_root(forest)

    def build_item_catalog(
        self,
        forest,
        log=None,
        resolved_text=None,
        reuse_snapshot_cache=False,
        overlay=None,
    ):
        return self.catalog.build(
            forest,
            log=log,
            resolved_text=resolved_text,
            reuse_snapshot_cache=reuse_snapshot_cache,
            overlay=overlay,
        )

    def build_item_entry(
        self,
        forest,
        resolved_text,
        section,
        log=None,
        overlay=None,
    ):
        return self.catalog.build_entry(
            forest,
            resolved_text,
            section,
            log=log,
            overlay=overlay,
        )

    def build_item_entry_from_block(
        self,
        forest,
        block_text,
        section,
        offset=0,
        log=None,
        overlay=None,
    ):
        return self.catalog.build_entry_from_block(
            forest,
            block_text,
            section,
            offset=offset,
            log=log,
            overlay=overlay,
        )

    def item_entry(self, tab_id, section):
        """Текущая проекция предмета из resolved-черновика/документа."""
        snapshot = self.documents.resolved_draft(tab_id)
        forest = self.ui.workspace_forest()
        if snapshot is None or forest is None:
            return None
        overlay = (
            self.ui.project_overlay()
            if self.ui.is_project_active()
            else None
        )
        found = section_block(snapshot.text, section)
        if found is not None:
            block_text, offset = found
            return self.build_item_entry_from_block(
                forest,
                block_text,
                section,
                offset,
                overlay=overlay,
            )
        return self.build_item_entry(
            forest,
            snapshot.text,
            section,
            overlay=overlay,
        )

    # -------------------------------------------------- создание и текст
    def edit_localization_text(self, text, key, value):
        return self.localization.edit_localization_text(text, key, value)

    def plan_item_creation(
        self,
        item_text,
        xml_text,
        known_sections,
        section,
        parent,
        parent_fields,
        project_name,
    ):
        return plan_item_creation(
            item_text,
            xml_text,
            known_sections,
            section,
            parent,
            parent_fields,
            project_name,
            localization=self.localization,
            assets=self.assets,
        )

    def project_tag(self, name):
        return project_tag(name, self.assets)

    def creation_paths(self, scan_dir, project_name):
        return creation_paths(scan_dir, project_name, self.assets)

    def item_text_edit_path(
        self,
        entry,
        field,
        project_name,
        scan_dir,
    ):
        return plan_item_text_edit_path(
            entry,
            field,
            project_name,
            scan_dir,
            assets=self.assets,
        )

    def plan_item_text_edit(
        self,
        entry,
        field,
        value,
        project_name,
        xml_path,
        xml_text,
    ):
        return build_item_text_edit_plan(
            entry,
            field,
            value,
            project_name,
            xml_path,
            xml_text,
            localization=self.localization,
            assets=self.assets,
        )

    def parent_fields(self, catalog, parent):
        return parent_fields(catalog, parent)

    def build_weapon_scope_variant(
        self,
        base_entry,
        variant_entry,
        scope_section,
        field_keys=(),
    ):
        return build_scope_variant(
            base_entry,
            variant_entry,
            scope_section,
            field_keys,
        )

    # -------------------------------------------------- иконки
    def read_texture_region(self, path, x, y, width, height):
        """Кэшированная иконка предмета через ``ctx.textures``."""
        return self.icons.read_region(path, x, y, width, height)

    def load_item_icons(self, catalog, log=None, progress=None):
        requests = []
        for entry in (getattr(catalog, "items", ()) or ()):
            if entry.icon_path is None:
                continue
            x, y, width, height = entry.icon_rect
            if x < 0 or y < 0 or width <= 0 or height <= 0:
                continue
            requests.append((
                entry.section,
                str(entry.icon_path),
                x,
                y,
                width,
                height,
            ))
        raw = self.icons.load(
            getattr(catalog, "cache_key", "") or "",
            requests,
            log=log,
            progress=progress,
        )
        return tuple(
            ItemIcon(
                section=str(section),
                width=int(region.width),
                height=int(region.height),
                rgba=bytes(region.rgba),
            )
            for section, region in (raw or ())
        )

    # -------------------------------------------------- локализация
    def localization_set(self, forest, overlay=None, log=None):
        table = self.localization.load(
            forest,
            config_dir=(
                getattr(forest, "scan_dir", None) if forest else None
            ),
            overlay=overlay,
            log=log,
        )
        return self.localization.build_index(table)

    def clear_memory(self):
        self.catalog.clear_memory()
        self.icons.clear_memory()
