# -*- coding: utf-8 -*-
"""Тестовые SDK-адаптеры для домена item_browser."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from sdk.features.documents import EffectiveText
from sdk.features.localization import LocalizationSet
from core.api import localization as localization_ops
from core.api import graphics as core_graphics
from core.services.tree import TreeServices
from core.tools.paths import path_key
from ui.platform.sdk_bridge import (
    AssetsApiAdapter,
    CacheApiAdapter,
    LocalizationApiAdapter,
    TaskApiAdapter,
    TextureApiAdapter,
)


class DiskDocuments:
    """EffectiveText поверх реальных файлов (для доменных тестов)."""

    def __init__(self, files=None):
        self.files = dict(files or {})

    def read_effective_text(self, path):
        key = Path(path)
        if key in self.files:
            return EffectiveText(text=str(self.files[key]), has_draft=True)
        if not key.is_file():
            return EffectiveText(text="", has_draft=False, exists=False)
        from core.tools.fs import read_text_safe

        return EffectiveText(text=read_text_safe(key), exists=True)

    def read_effective_bytes(self, path):
        key = Path(path)
        if not key.is_file():
            return SimpleNamespace(data=b"", has_draft=False, exists=False)
        return SimpleNamespace(data=key.read_bytes(), has_draft=False)


class SimplePaths:
    def key(self, path):
        return path_key(path)

    def same(self, left, right):
        return path_key(left) == path_key(right)


class FakeLocalizationService:
    """Фейковый бэкенд локализации для адаптера LocalizationApi."""

    def __init__(self, table=None, signature="test-localization"):
        self.table = table
        self._signature = signature

    def version(self):
        return 4

    def signature(self, forest=None, config_dir=None, overlay=None):
        return self._signature

    def load(
        self,
        forest=None,
        *,
        config_dir=None,
        log=None,
        overlay=None,
    ):
        if self.table is None:
            from sdk.features.localization import LocalizationTable

            return LocalizationTable(language="rus")
        return self.table

    def edit_localization_text(self, text, key, value):
        from core.localization import edit_localization_text

        return edit_localization_text(text, key, value)

    def append_localization_strings(self, text, entries, **kwargs):
        from core.localization import append_localization_strings

        return append_localization_strings(text, entries, **kwargs)

    def localization_string_ids(self, text):
        from core.localization import localization_string_ids

        return localization_string_ids(text)


class FakeLocalizationIndex:
    def build(self, table, signature=""):
        entries = {}
        strings = {}
        if table is not None:
            entries = dict(getattr(table, "entries", {}) or {})
            strings = dict(getattr(table, "strings", {}) or {})
        keys = tuple(sorted(strings))
        lower = tuple(sorted(keys, key=str.lower))
        by_lower = {}
        for key in lower:
            by_lower.setdefault(key.lower(), key)
        return LocalizationSet(
            keys=keys,
            lower_keys=lower,
            by_lower=by_lower,
            strings=strings,
            entries=entries,
            signature=signature,
        )


def make_domain_ctx(
    root,
    *,
    cache_service=None,
    resolver=None,
    localization=None,
    localization_index=None,
    documents=None,
    process_executor=None,
    assets=None,
    textures=None,
    tasks=None,
):
    from core.cache.service import CacheService

    cache = cache_service or CacheService()
    cache_root = Path(root) / "cache-v2"
    cache_api = CacheApiAdapter(cache, cache_root=cache_root)
    assets_api = AssetsApiAdapter(assets or TreeServices(None, None))
    loc_service = localization or FakeLocalizationService()
    loc_index = localization_index or FakeLocalizationIndex()
    loc_api = LocalizationApiAdapter(
        loc_service,
        loc_index,
        ops=localization_ops,
    )
    docs = documents or DiskDocuments()
    tasks_api = tasks or TaskApiAdapter(
        None,
        process_executor=process_executor,
    )
    textures_api = TextureApiAdapter(textures or core_graphics)
    services = SimpleNamespace(
        assemble_resolved=(
            resolver.assemble_resolved
            if resolver is not None
            else lambda *a, **k: ("", [])
        )
    )
    ui = SimpleNamespace(
        workspace_forest=lambda: None,
        project_overlay=lambda: None,
        is_project_active=lambda: False,
    )
    return SimpleNamespace(
        cache=cache_api,
        assets=assets_api,
        localization=loc_api,
        documents=docs,
        services=services,
        tasks=tasks_api,
        textures=textures_api,
        paths=SimplePaths(),
        ui=ui,
        _cache_service=cache,
    )


__all__ = [
    "DiskDocuments",
    "FakeItemDomain",
    "FakeLocalizationIndex",
    "FakeLocalizationService",
    "SimplePaths",
    "make_domain_ctx",
    "make_viewer_feature",
]


class FakeItemDomain:
    """Доменный фасад для UI-тестов поверх модульных функций."""

    def __init__(self, entry=None, localization=None, assets=None):
        from core.services.tree import TreeServices
        from ui.platform.sdk_bridge import AssetsApiAdapter

        self.entry = entry
        self.localization = localization or FakeLocalizationService()
        self.assets = assets or AssetsApiAdapter(TreeServices(None, None))

    def item_entry(self, tab_id, section):
        if callable(self.entry):
            return self.entry(tab_id, section)
        return self.entry

    def build_item_entry(self, forest, text, section, log=None, overlay=None):
        return self.item_entry(None, section)

    def build_item_entry_from_block(
        self, forest, block_text, section, offset=0, log=None, overlay=None
    ):
        return self.item_entry(None, section)

    def edit_localization_text(self, text, key, value):
        return self.localization.edit_localization_text(text, key, value)

    def plan_item_creation(self, *args):
        from modules.item_browser.domain import creation

        return creation.plan_item_creation(
            *args,
            localization=self.localization,
            assets=self.assets,
        )

    def project_tag(self, name):
        from modules.item_browser.domain import creation

        return creation.project_tag(name, self.assets)

    def creation_paths(self, scan_dir, project_name):
        from modules.item_browser.domain import creation

        return creation.creation_paths(scan_dir, project_name, self.assets)

    def item_text_edit_path(self, entry, field, project_name, scan_dir):
        from modules.item_browser.domain import text_edit

        return text_edit.item_text_edit_path(
            entry, field, project_name, scan_dir, assets=self.assets
        )

    def plan_item_text_edit(
        self, entry, field, value, project_name, xml_path, xml_text
    ):
        from modules.item_browser.domain import text_edit

        return text_edit.plan_item_text_edit(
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
        from modules.item_browser.domain import creation

        return creation.parent_fields(catalog, parent)

    def build_weapon_scope_variant(self, *args):
        from modules.item_browser.domain import scope_variants

        return scope_variants.build_weapon_scope_variant(*args)


def make_viewer_feature(ctx, session=None, **kwargs):
    """Создать ItemViewerFeature, передав домен из тестового ctx."""
    from modules.item_browser.item_viewer import ItemViewerFeature

    domain = getattr(ctx, "items", None)
    kwargs.setdefault("domain", domain)
    return ItemViewerFeature(ctx, session, **kwargs)
