# -*- coding: utf-8 -*-
"""UI и сценарии окна прицелов оружия (item_browser)."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401
from tests.item_domain_support import make_viewer_feature

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QMenu, QShortcut
from tests.qt_support import qapp
from sdk.features.items import (
    ItemCatalog,
    ItemEntry,
    ItemField,
    ItemWeaponScopeGroup,
    ItemWeaponScopeVariant,
)
from ui.bus import EventBus
from modules.item_browser.item_viewer import (
    ItemCardView,
    ItemViewerFeature,
    ItemViewerWindow,
    WeaponScopesWindow,
    _scope_icon,
    build_item_rows,
)

_app = qapp()


def _base_item():
    return ItemEntry(
        section="wpn_saiga12s_isg",
        fields=(
            ItemField("kind", "w_shotgun", 10),
            ItemField("parent_section", "wpn_saiga12s_isg", 11),
            ItemField("inv_weight", "3.200", 12),
            ItemField("hud", "wpn_saiga12s_isg_hud", 13),
            ItemField("inv_name", "st_wpn_saiga12s_isg", 14),
            ItemField("inv_grid_x", "2", 15),
            ItemField("inv_grid_y", "22", 16),
            ItemField("inv_grid_width", "10", 17),
            ItemField("inv_grid_height", "4", 18),
            ItemField("icons_texture", r"ui\ui_raid_hd_shotguns", 19),
        ),
        icon_texture=r"ui\ui_raid_hd_shotguns",
        name_text="Kalashnikov USA Saiga-12 ISG",
    )


def _scope_item():
    return ItemEntry(
        section="0kp2",
        fields=(
            ItemField("kind", "w_misc", 40),
            ItemField("class", "WP_SCOPE", 41),
            ItemField("inv_name", "st_addon_scope_0kp2", 43),
            ItemField("inv_grid_x", "28", 44),
            ItemField("inv_grid_y", "10", 45),
            ItemField("inv_grid_width", "2", 46),
            ItemField("inv_grid_height", "2", 47),
            ItemField("icons_texture", r"ui\ui_raid_hd_aattachments", 48),
        ),
        icon_texture=r"ui\ui_raid_hd_aattachments",
        name_text="Прицел 0КП2",
        icon_x=28,
        icon_y=10,
        icon_width=2,
        icon_height=2,
    )


def _variant_item():
    return ItemEntry(
        section="wpn_saiga12s_isg_0kp2",
        fields=(
            ItemField("kind", "w_shotgun", 30),
            ItemField("parent_section", "wpn_saiga12s_isg", 31),
            ItemField("inv_weight", "3.400", 32),
            ItemField("hud", "wpn_saiga12s_isg_0kp2_hud", 33),
            ItemField("1icon_layer", "0kp2_x", 34),
            ItemField("1icon_layer_x", "120", 35),
            ItemField("1icon_layer_y", "-18", 36),
            ItemField("inv_name", "st_wpn_saiga12s_isg", 37),
        ),
        icon_texture=r"ui\ui_raid_hd_shotguns",
        name_text="Kalashnikov USA Saiga-12 ISG",
        icon_x=2,
        icon_y=22,
        icon_width=10,
        icon_height=4,
    )


def _normal_item():
    return ItemEntry(
        section="medkit",
        fields=(
            ItemField("kind", "i_med", 2),
            ItemField("inv_name", "st_medkit", 3),
        ),
        name_text="Аптечка",
    )


def _scope_group():
    base = _base_item()
    variant = _variant_item()
    scope = _scope_item()
    delta = ItemWeaponScopeVariant(
        section=variant.section,
        scope_section=scope.section,
        fields=tuple(
            ItemField(key, value, line)
            for key, value, line in (
                ("1icon_layer", "0kp2_x", 34),
                ("1icon_layer_x", "120", 35),
                ("1icon_layer_y", "-18", 36),
                ("hud", "wpn_saiga12s_isg_0kp2_hud", 33),
                ("inv_weight", "3.400", 32),
            )
        ),
    )
    return ItemWeaponScopeGroup(
        base_section=base.section,
        variants=(delta,),
    )


def _catalog():
    return ItemCatalog(
        source_path=Path("system.ltx"),
        items=(_normal_item(), _base_item(), _scope_item(), _variant_item()),
        scope_groups=(_scope_group(),),
        scope_field_keys=(
            "1icon_layer",
            "1icon_layer_x",
            "1icon_layer_y",
            "hud",
            "inv_weight",
        ),
    )


class _Ui:
    def __init__(self):
        self.windows = []
        self.closed_windows = []
        self.tabs = []
        self.errors = []
        self.status = []
        self.logs = []

    def open_window(self, spec, window):
        self.windows.append((spec, window))
        return True

    def close_module_window(self, key):
        self.closed_windows.append(key)
        return True

    def open_tab(self, spec, widget):
        self.tabs.append((spec, widget))
        return True

    def is_project_active(self):
        return True

    def show_error(self, message):
        self.errors.append(str(message))

    def set_status(self, *args, **kwargs):
        self.status.append(args)

    def log(self, message):
        self.logs.append(str(message))

    def theme_color(self, name, fallback=None):
        return fallback

    def project_overlay(self):
        return None

    def register_action_handler(self, action, handler, priority=0):
        return SimpleNamespace(unsubscribe=lambda: None)


class _Tasks:
    def run(self, work, on_done=None, on_log=None, **kwargs):
        result = work(lambda _message: None)
        if on_done is not None:
            on_done(result, None)
        return True

    def operation_active(self, operation_key):
        return False


class _Ctx:
    def __init__(self):
        self.ui = _Ui()
        self.tasks = _Tasks()
        self.events = EventBus()
        self.services = None
        self.documents = None
        self.projects = self.ui
        self.items = _Items(self)
        self.paths = SimpleNamespace(
            key=lambda value: str(Path(value)).lower(),
        )


class _Items:
    def __init__(self, ctx):
        self._ctx = ctx
        self.edits = []

    def item_entry(self, tab_id, section):
        return None

    def build_item_entry(self, forest, text, section, log=None, overlay=None):
        return None

    def build_item_entry_from_block(
        self,
        forest,
        block_text,
        section,
        offset=0,
        log=None,
        overlay=None,
    ):
        return None

    def build_weapon_scope_variant(
        self,
        base_entry,
        variant_entry,
        scope_section,
        field_keys=(),
    ):
        variant_values = {
            field.key.lower(): field
            for field in variant_entry.fields
        }
        keys = tuple(field_keys or ())
        if not keys:
            base_values = {
                field.key.lower(): field.value
                for field in base_entry.fields
            }
            keys = tuple(
                sorted(
                    {
                        field.key
                        for field in variant_entry.fields
                        if base_values.get(field.key.lower())
                        != field.value
                    },
                    key=str.lower,
                )
            )
        fields = []
        for key in keys:
            field = variant_values.get(str(key).lower())
            if field is not None:
                fields.append(
                    ItemField(field.key, field.value, field.line_number)
                )
            else:
                fields.append(ItemField(str(key), "", 0))
        return ItemWeaponScopeVariant(
            section=variant_entry.section,
            scope_section=scope_section,
            fields=tuple(fields),
        )


class _Documents:
    def retain_resolved_document(self, tab_id):
        return True

    def release_resolved_document(self, tab_id):
        return True

    def resolved_draft(self, tab_id):
        return None

    def resolved_document_title(self, tab_id):
        return "[Res]system.ltx"

    def has_resolved_document(self, tab_id):
        return True

    def open_resolved_document(self, tab_id, line_number=None):
        return True


class _Session:
    has_tree = True
    forest = object()
    config_dir = None


class ScopeCatalogRowsTest(unittest.TestCase):
    def test_variant_rows_are_hidden_and_searchable_through_base(self):
        rows = build_item_rows(
            _catalog().items,
            _catalog().scope_groups,
        )
        sections = [row.entry.section for row in rows]
        self.assertNotIn("wpn_saiga12s_isg_0kp2", sections)
        self.assertIn("wpn_saiga12s_isg", sections)
        self.assertIn("0kp2", sections)
        base_row = next(
            row for row in rows
            if row.entry.section == "wpn_saiga12s_isg"
        )
        self.assertIn("wpn_saiga12s_isg_0kp2", base_row.search_text)
        self.assertIn("0kp2", base_row.search_text)
        self.assertIn("прицел 0кп2", base_row.search_text)

    def test_preview_card_shows_scope_button_only_for_scope_base(self):
        calls = []
        window = ItemViewerWindow(
            has_scopes=lambda section: section == "wpn_saiga12s_isg",
            on_open_scopes=calls.append,
        )
        window.set_catalog(_catalog(), {})
        window.select_section("wpn_saiga12s_isg_0kp2")
        _app.processEvents()
        self.assertEqual(
            window.card.entry().section,
            "wpn_saiga12s_isg",
        )
        self.assertFalse(window.card.scopes_btn.isHidden())
        window.card.scopes_btn.click()
        self.assertEqual(calls, ["wpn_saiga12s_isg"])

        window.select_section("medkit")
        _app.processEvents()
        self.assertTrue(window.card.scopes_btn.isHidden())
        window.close()

    def test_scope_window_lists_scope_and_shows_changed_fields(self):
        edits = []
        row = build_scope_rows_for_test()
        window = WeaponScopesWindow(
            base_section="wpn_saiga12s_isg",
            get_image=lambda section: None,
            can_edit=lambda: True,
            on_field_edit=lambda section, key, value: (
                edits.append((section, key, value)) or True
            ),
        )
        window.set_scope_rows(
            "wpn_saiga12s_isg",
            _base_item(),
            row,
        )
        window.resize(1000, 700)
        window.show()
        _app.processEvents()

        self.assertEqual(window.model.rowCount(), 1)
        self.assertEqual(window.model.row_at(0).label, "Прицел 0КП2\n[0kp2]")
        self.assertEqual(
            window.card.entry().section,
            "wpn_saiga12s_isg_0kp2",
        )
        keys = [
            window.card.fields_table.item(i, 0).text()
            for i in range(window.card.fields_table.rowCount())
        ]
        self.assertEqual(
            keys,
            [
                "1icon_layer",
                "1icon_layer_x",
                "1icon_layer_y",
                "hud",
                "inv_weight",
            ],
        )
        self.assertEqual(
            window.card.fields_table.item(4, 1).text(),
            "3.400",
        )
        window.card.fields_table.item(4, 1).setText("3.500")
        self.assertEqual(
            edits,
            [
                (
                    "wpn_saiga12s_isg_0kp2",
                    "inv_weight",
                    "3.500",
                )
            ],
        )
        window.close()

    def test_scope_icon_mask_decodes_and_tints(self):
        icon = _scope_icon(None)
        self.assertFalse(icon.isNull())
        pixmap = icon.pixmap(24, 24)
        self.assertFalse(pixmap.isNull())
        self.assertGreater(pixmap.width(), 0)

    def test_fixed_model_blank_row_can_be_edited(self):
        from modules.item_browser.item_viewer import build_scope_rows

        edits = []
        variant = ItemWeaponScopeVariant(
            section="wpn_saiga12s_isg_0kp2",
            scope_section="0kp2",
            fields=(
                ItemField("inv_weight", "3.400", 32),
                ItemField("scope_texture", "", 0),
            ),
        )
        rows = build_scope_rows((variant,), {"0kp2": _scope_item()})
        window = WeaponScopesWindow(
            base_section="wpn_saiga12s_isg",
            get_image=lambda section: None,
            can_edit=lambda: True,
            on_field_edit=lambda section, key, value: (
                edits.append((section, key, value)) or True
            ),
        )
        window.set_scope_rows(
            "wpn_saiga12s_isg",
            _base_item(),
            rows,
        )
        self.assertEqual(
            window.card.fields_table.item(1, 0).text(),
            "scope_texture",
        )
        flags = window.card.fields_table.item(1, 1).flags()
        self.assertTrue(bool(flags & Qt.ItemIsEditable))
        window.card.fields_table.item(1, 1).setText("new_reticle")
        self.assertEqual(
            edits,
            [
                (
                    "wpn_saiga12s_isg_0kp2",
                    "scope_texture",
                    "new_reticle",
                )
            ],
        )
        window.close()

    def test_scope_button_order_in_preview_and_tab_card(self):
        preview = ItemCardView(
            get_entry=lambda: _base_item(),
            get_image=lambda section: None,
            can_edit=lambda: False,
            on_open_as_tab=lambda section: None,
            has_scopes=lambda section: section == "wpn_saiga12s_isg",
            on_open_scopes=lambda section: None,
            preview=True,
        )
        preview.refresh(_base_item())
        top = preview.layout().itemAt(0).layout()
        self.assertLess(
            top.indexOf(preview.scopes_btn),
            top.indexOf(preview.open_tab_btn),
        )
        self.assertFalse(preview.scopes_btn.isHidden())

        tab = ItemCardView(
            get_entry=lambda: _base_item(),
            get_image=lambda section: None,
            can_edit=lambda: False,
            on_open_document=lambda: None,
            has_scopes=lambda section: section == "wpn_saiga12s_isg",
            on_open_scopes=lambda section: None,
            preview=False,
        )
        tab.refresh(_base_item())
        top = tab.layout().itemAt(0).layout()
        self.assertLess(
            top.indexOf(tab.scopes_btn),
            top.indexOf(tab.open_doc_btn),
        )
        self.assertFalse(tab.scopes_btn.isHidden())

    def test_only_standalone_card_owns_ctrl_s(self):
        def keys(widget):
            return {
                shortcut.key().toString()
                for shortcut in widget.findChildren(QShortcut)
            }

        preview = ItemCardView(
            get_entry=lambda: _base_item(),
            get_image=lambda section: None,
            can_edit=lambda: False,
            on_save=lambda: None,
            preview=True,
        )
        self.assertNotIn("Ctrl+S", keys(preview))

        tab = ItemCardView(
            get_entry=lambda: _base_item(),
            get_image=lambda section: None,
            can_edit=lambda: False,
            on_save=lambda: None,
            preview=False,
        )
        self.assertIn("Ctrl+S", keys(tab))


def build_scope_rows_for_test():
    from modules.item_browser.item_viewer import build_scope_rows

    entries = {
        "0kp2": _scope_item(),
        "wpn_saiga12s_isg_0kp2": _variant_item(),
    }
    return build_scope_rows(_scope_group().variants, entries)


class FeatureScopeWindowTest(unittest.TestCase):
    def setUp(self):
        self.ctx = _Ctx()
        self.ctx.documents = _Documents()
        self.feature = make_viewer_feature(self.ctx, _Session())
        self.feature._tab_id = "base.resolved:system.ltx"
        self.feature._install_catalog_index(_catalog())
        self.feature._images = {}
        self.feature._window = SimpleNamespace(
            set_catalog=lambda *args: None,
            set_refresh_pending=lambda *args: None,
            entry_for_section=lambda section: (
                _base_item()
                if str(section).lower() == "wpn_saiga12s_isg"
                else None
            ),
            card=None,
        )

    def tearDown(self):
        self.feature.close()

    def test_open_scopes_reuses_one_window_per_weapon(self):
        self.assertTrue(
            self.feature._open_weapon_scopes(
                self.feature._tab_id,
                "wpn_saiga12s_isg_0kp2",
            )
        )
        first = self.ctx.ui.windows[-1][1]
        self.assertIsInstance(first, WeaponScopesWindow)
        self.assertTrue(
            self.feature._open_weapon_scopes(
                self.feature._tab_id,
                "wpn_saiga12s_isg",
            )
        )
        second = self.ctx.ui.windows[-1][1]
        self.assertIs(first, second)
        self.assertEqual(
            self.ctx.ui.windows[-1][0].key,
            "item_browser.weapon_scopes:wpn_saiga12s_isg",
        )
        self.assertEqual(len(self.ctx.ui.windows), 2)
        first.close()

    def test_canonical_section_redirects_variant_to_base(self):
        self.assertEqual(
            self.feature._canonical_section(
                "wpn_saiga12s_isg_0kp2"
            ),
            "wpn_saiga12s_isg",
        )
        opened = []
        self.feature.show = lambda: None
        self.feature.open_card = lambda tab_id, section: opened.append(
            (tab_id, section)
        )
        self.assertTrue(
            self.feature.accept_item_section(
                SimpleNamespace(section="wpn_saiga12s_isg_0kp2")
            )
        )
        self.assertEqual(
            opened,
            [("base.resolved:system.ltx", "wpn_saiga12s_isg")],
        )

    def test_open_card_redirects_variant_and_shows_scope_button(self):
        self.feature.open_card(
            self.feature._tab_id,
            "wpn_saiga12s_isg_0kp2",
        )
        spec, card = self.ctx.ui.tabs[-1]
        self.assertEqual(
            spec.id,
            "base.resolved:system.ltx#item:wpn_saiga12s_isg",
        )
        self.assertFalse(card.scopes_btn.isHidden())
        self.feature.open_card(
            self.feature._tab_id,
            "wpn_saiga12s_isg_0kp2",
        )
        self.assertEqual(len(self.ctx.ui.tabs), 2)
        self.assertIs(self.ctx.ui.tabs[-1][1], card)

    def test_tab_request_canonicalizes_variant_to_base(self):
        self.assertTrue(
            self.feature._on_tab_requested(
                "base.resolved:system.ltx#item:wpn_saiga12s_isg_0kp2"
            )
        )
        spec, card = self.ctx.ui.tabs[-1]
        self.assertEqual(
            spec.id,
            "base.resolved:system.ltx#item:wpn_saiga12s_isg",
        )
        self.assertFalse(card.scopes_btn.isHidden())
        self.assertFalse(
            self.feature._on_tab_requested("base.resolved:system.ltx#item:")
        )

    def test_scope_card_edits_variant_section_fields(self):
        edits = []
        self.feature._apply_field = lambda tab_id, section, key, value: (
            edits.append((tab_id, section, key, value)) or True
        )
        self.assertTrue(
            self.feature._open_weapon_scopes(
                self.feature._tab_id,
                "wpn_saiga12s_isg",
            )
        )
        window = self.ctx.ui.windows[-1][1]
        _app.processEvents()
        table = window.card.fields_table
        row = next(
            index
            for index in range(table.rowCount())
            if table.item(index, 0).text() == "inv_weight"
        )
        item = table.item(row, 1)
        self.assertTrue(bool(item.flags() & Qt.ItemIsEditable))
        item.setText("3.500")
        self.assertEqual(
            edits,
            [
                (
                    self.feature._tab_id,
                    "wpn_saiga12s_isg_0kp2",
                    "inv_weight",
                    "3.500",
                )
            ],
        )
        window.close()

    def test_scope_refresh_recomputes_fields_after_variant_edit(self):
        self.feature._open_weapon_scopes(
            self.feature._tab_id,
            "wpn_saiga12s_isg",
        )
        window = self.ctx.ui.windows[-1][1]
        edited = ItemEntry(
            section="wpn_saiga12s_isg_0kp2",
            fields=(
                ItemField("kind", "w_shotgun", 30),
                ItemField("parent_section", "wpn_saiga12s_isg", 31),
                ItemField("inv_weight", "3.200", 32),
                ItemField("hud", "wpn_saiga12s_isg_0kp2_hud", 33),
                ItemField("1icon_layer", "0kp2_x", 34),
                ItemField("1icon_layer_x", "140", 35),
                ItemField("1icon_layer_y", "-18", 36),
            ),
        )
        self.feature._apply_entry_refresh(
            self.feature._tab_id,
            "wpn_saiga12s_isg_0kp2",
            edited,
        )
        self.assertEqual(
            window._current_entry.section,
            "wpn_saiga12s_isg_0kp2",
        )
        values = {
            window.card.fields_table.item(i, 0).text():
            window.card.fields_table.item(i, 1).text()
            for i in range(window.card.fields_table.rowCount())
        }
        self.assertEqual(values["inv_weight"], "3.200")
        self.assertEqual(values["1icon_layer_x"], "140")
        self.assertEqual(values["hud"], "wpn_saiga12s_isg_0kp2_hud")
        window.close()


if __name__ == "__main__":
    unittest.main()
