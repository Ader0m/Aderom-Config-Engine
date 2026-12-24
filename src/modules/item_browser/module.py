# -*- coding: utf-8 -*-
"""Модуль просмотра предметов.

Модуль владеет доменом (каталог, иконки, локализация предметов,
создание, правка текста, прицельные варианты) и UI. Наружу доступны
capability ``items.catalog`` и ``item.section.dragdrop``; действие
«Открыть карточку предмета» регистрируется общим механизмом действий
редактора для секции под курсором.
"""

from __future__ import annotations

from pathlib import Path

from sdk import ModuleBase
from sdk.contracts.events import Events
from sdk.features.items import ITEM_SECTION_MIME
from sdk.features.projects import ProjectSetting, ProjectSettingChoice

from .domain import ItemDomainService
from .item_viewer import (
    ITEM_BROWSER_COLUMNS_SETTING_KEY,
    ItemViewerFeature,
)
from .session import ItemSession


ITEM_BROWSER_COLUMNS_SETTING = ProjectSetting(
    key=ITEM_BROWSER_COLUMNS_SETTING_KEY,
    label="Положение столбцов в просмотре предметов",
    kind="choice",
    default="current",
    choices=(
        ProjectSettingChoice(
            value="current",
            label="Как сейчас",
        ),
        ProjectSettingChoice(
            value="default",
            label="По умолчанию",
        ),
    ),
    description=(
        "Начальное положение столбцов таблицы в окне просмотра "
        "предметов. «Как сейчас» копирует текущие глобальные "
        "настройки ACE, «По умолчанию» сбрасывает столбцы к базовому "
        "порядку. Дальше положение сохраняется отдельно для каждого "
        "проекта."
    ),
)


class _ItemCatalogProvider:
    """Реализация ``ItemCatalogApi`` поверх домена модуля."""

    def __init__(self, domain):
        self._domain = domain

    def item_catalog_root(self, forest):
        return self._domain.item_catalog_root(forest)

    def build_item_catalog(
        self,
        forest,
        log=None,
        resolved_text=None,
        reuse_snapshot_cache=False,
        overlay=None,
    ):
        return self._domain.build_item_catalog(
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
        return self._domain.build_item_entry(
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
        return self._domain.build_item_entry_from_block(
            forest,
            block_text,
            section,
            offset=offset,
            log=log,
            overlay=overlay,
        )

    def edit_localization_text(self, text, key, value):
        return self._domain.edit_localization_text(text, key, value)

    def read_texture_region(self, path, x, y, width, height):
        return self._domain.read_texture_region(path, x, y, width, height)

    def load_item_icons(self, catalog, log=None, progress=None):
        return self._domain.load_item_icons(
            catalog,
            log=log,
            progress=progress,
        )

    def item_entry(self, tab_id, section):
        return self._domain.item_entry(tab_id, section)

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
        return self._domain.plan_item_creation(
            item_text,
            xml_text,
            known_sections,
            section,
            parent,
            parent_fields,
            project_name,
        )

    def creation_paths(self, scan_dir, project_name):
        return self._domain.creation_paths(scan_dir, project_name)

    def item_text_edit_path(
        self,
        entry,
        field,
        project_name,
        scan_dir,
    ):
        return self._domain.item_text_edit_path(
            entry,
            field,
            project_name,
            scan_dir,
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
        return self._domain.plan_item_text_edit(
            entry,
            field,
            value,
            project_name,
            xml_path,
            xml_text,
        )

    def parent_fields(self, catalog, parent):
        return self._domain.parent_fields(catalog, parent)

    def build_weapon_scope_variant(
        self,
        base_entry,
        variant_entry,
        scope_section,
        field_keys=(),
    ):
        return self._domain.build_weapon_scope_variant(
            base_entry,
            variant_entry,
            scope_section,
            field_keys,
        )


class _ItemSectionDropProvider:
    """Реализация ``ItemSectionDropApi`` для предметных секций."""

    def __init__(self, feature):
        self._feature = feature

    def accept_item_section(self, data) -> bool:
        return self._feature.accept_item_section(data)


class ItemBrowserModule(ModuleBase):
    ITEM_VIEWER_COMMAND = "item_browser.item_viewer"
    ITEMS_CATALOG_VERSION = "1.2.0"
    ITEM_SECTION_DRAGDROP_VERSION = "1.0.0"
    OPEN_CARD_LABEL = "Открыть карточку предмета"

    def init(self, ctx):
        super().init(ctx)
        self.session = ItemSession(ctx)
        self._domain = ItemDomainService(ctx)
        self._item_viewer = ItemViewerFeature(
            ctx,
            self.session,
            attach_hints=ctx.ui.attach_text_hints,
            domain=self._domain,
        )
        self._setting_registered = False
        self._subs = [
            ctx.events.subscribe(
                Events.CLEAN_RUN_STARTED,
                self._on_clean_run_started,
            ),
            ctx.events.subscribe(
                Events.UI_THEME_CHANGED,
                self._on_theme_changed,
            ),
        ]

    def _on_clean_run_started(self, payload=None):
        if payload:
            self.session.config_dir = Path(str(payload))

    def _on_theme_changed(self, _payload=None):
        try:
            self._item_viewer.refresh_theme()
        except Exception:
            self.ctx.log("item_browser: не удалось обновить тему")

    def _can_open_item_card(self, context):
        return bool(
            getattr(context, "tab_id", "")
            and getattr(context, "section", "")
            and getattr(context, "document_format", "") != "xml"
        )

    def _open_item_card_at_cursor(self, context):
        tab_id = str(getattr(context, "tab_id", "") or "")
        section = str(getattr(context, "section", "") or "")
        if not tab_id or not section:
            return False
        self._item_viewer.open_card(tab_id, section)
        return True

    def register(self, ctx):
        try:
            self._setting_registered = bool(
                ctx.projects.register_project_setting(
                    ITEM_BROWSER_COLUMNS_SETTING
                )
            )
        except AttributeError:
            self._setting_registered = False
        ctx.capabilities.provide(
            "items.catalog",
            self.ITEMS_CATALOG_VERSION,
            _ItemCatalogProvider(self._domain),
        )
        ctx.capabilities.provide(
            "item.section.dragdrop",
            self.ITEM_SECTION_DRAGDROP_VERSION,
            _ItemSectionDropProvider(self._item_viewer),
        )
        ctx.ui.register_menu(
            "Инструменты",
            "Просмотр игровых предметов",
            self._item_viewer.show,
            "Ctrl+I",
        )
        ctx.commands.register(
            self.ITEM_VIEWER_COMMAND,
            self._item_viewer.show,
        )
        ctx.ui.register_editor_section_action(
            self.OPEN_CARD_LABEL,
            self._open_item_card_at_cursor,
            shortcut="Ctrl+Shift+I",
            predicate=self._can_open_item_card,
        )
        ctx.ui.register_drop_mime(ITEM_SECTION_MIME)

    def activate(self, ctx):
        ctx.log("Модуль просмотра предметов активирован.")

    def deactivate(self, ctx):
        if getattr(self, "_setting_registered", False):
            try:
                ctx.projects.unregister_project_setting(
                    ITEM_BROWSER_COLUMNS_SETTING.key
                )
            except Exception:
                pass
            self._setting_registered = False
        for sub in self._subs:
            try:
                sub.unsubscribe()
            except Exception:
                pass
        self._subs.clear()
        self._item_viewer.close()
        ctx.log("Модуль просмотра предметов деактивирован.")


MODULE = ItemBrowserModule()
