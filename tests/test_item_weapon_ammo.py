# -*- coding: utf-8 -*-
"""Патроны оружия в просмотре предметов (item_browser)."""

import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401
from tests.item_domain_support import make_viewer_feature

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage
from tests.qt_support import qapp
from sdk.features.items import (
    ItemCatalog,
    ItemEntry,
    ItemField,
)
from ui.bus import EventBus
from modules.item_browser.item_viewer import (
    ItemCardView,
    ItemViewerFeature,
    ItemViewerWindow,
    WeaponAmmoWindow,
    _ammo_icon,
    build_ammo_rows,
)
from modules.item_browser.weapon_ammo import (
    add_ammo_class_section,
    is_ammo_entry,
    is_selectable_ammo_entry,
    is_weapon_entry,
    parse_ammo_class,
    remove_ammo_class_section,
    weapon_ammo_sections,
)

_app = qapp()


def _weapon(ammo_class="ammo_5.45x39_fmj, ammo_5.45x39_ap", section="wpn_abakan"):
    return ItemEntry(
        section=section,
        fields=(
            ItemField("kind", "w_rifle", 10),
            ItemField(
                "ammo_class",
                ammo_class,
                11,
            ),
            ItemField("inv_name", "st_wpn_abakan", 12),
        ),
        name_text="AH-94",
        icon_x=25,
        icon_y=0,
        icon_width=5,
        icon_height=2,
    )


def _ammo(section, name="", fake=False):
    fields = [
        ItemField("kind", "w_ammo", 20),
        ItemField("class", "AMMO_S", 21),
        ItemField("inv_name", name or section, 22),
        ItemField("cost", "10", 24),
    ]
    if fake:
        fields.append(ItemField("fake_ammo", "true", 23))
    return ItemEntry(
        section=section,
        fields=tuple(fields),
        name_text=name or section,
        icon_x=55,
        icon_y=14,
        icon_width=2,
        icon_height=1,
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


def _catalog():
    return ItemCatalog(
        source_path=Path("system.ltx"),
        items=(
            _weapon(),
            _ammo("ammo_5.45x39_fmj", "5.45 FMJ"),
            _ammo("ammo_5.45x39_ap", "5.45 AP"),
            _ammo("ammo_7.62x39_ap", "7.62 AP"),
            _ammo("ammo_knife", "Нож", fake=True),
            _normal_item(),
            ItemEntry(
                section="wpn_knife",
                fields=(
                    ItemField("kind", "w_melee", 30),
                    ItemField("show_ammo", "false", 31),
                    ItemField("ammo_class", "ammo_knife", 32),
                ),
            ),
            ItemEntry(
                section="acog",
                fields=(
                    ItemField("kind", "w_misc", 33),
                    ItemField("class", "WP_SCOPE", 34),
                    ItemField("repair_type", "scope", 35),
                    ItemField("inv_name_short", "st_addon_scope_acog", 36),
                ),
            ),
        ),
    )


class WeaponAmmoRulesTest(unittest.TestCase):
    def test_weapon_and_ammo_detection(self):
        self.assertTrue(is_weapon_entry(_weapon()))
        self.assertFalse(is_weapon_entry(_ammo("ammo_5.45x39_fmj")))
        self.assertFalse(is_weapon_entry(_normal_item()))
        scope = next(
            entry for entry in _catalog().items if entry.section == "acog"
        )
        self.assertFalse(is_weapon_entry(scope))
        self.assertFalse(
            is_weapon_entry(
                ItemEntry(
                    section="wpn_knife",
                    fields=(
                        ItemField("kind", "w_melee"),
                        ItemField("show_ammo", "false"),
                    ),
                )
            )
        )
        self.assertTrue(is_ammo_entry(_ammo("ammo_5.45x39_fmj")))
        self.assertFalse(is_ammo_entry(_weapon()))
        self.assertFalse(
            is_selectable_ammo_entry(_ammo("ammo_knife", fake=True))
        )
        self.assertTrue(
            is_selectable_ammo_entry(_ammo("ammo_5.45x39_fmj"))
        )

    def test_parse_add_and_remove_ammo_class(self):
        self.assertEqual(
            parse_ammo_class(" ammo_a, ammo_b ,, \"ammo_c\" "),
            ("ammo_a", "ammo_b", "ammo_c"),
        )
        self.assertEqual(
            weapon_ammo_sections(_weapon("ammo_a, ammo_b")),
            ("ammo_a", "ammo_b"),
        )
        value, changed = add_ammo_class_section(
            "ammo_a, ammo_b",
            "ammo_c",
        )
        self.assertTrue(changed)
        self.assertEqual(value, "ammo_a, ammo_b, ammo_c")

        value, changed = add_ammo_class_section(value, "AMMO_C")
        self.assertFalse(changed)
        self.assertEqual(value, "ammo_a, ammo_b, ammo_c")

        value, changed = remove_ammo_class_section(value, "ammo_b")
        self.assertTrue(changed)
        self.assertEqual(value, "ammo_a, ammo_c")

        value, changed = remove_ammo_class_section(value, "ammo_missing")
        self.assertFalse(changed)
        self.assertEqual(value, "ammo_a, ammo_c")

    def test_ammo_rows_mark_current_and_reuse_entries(self):
        entries = _catalog().items
        by_section = {entry.section.lower(): entry for entry in entries}
        selectable = tuple(
            entry for entry in entries if is_selectable_ammo_entry(entry)
        )
        active = ("ammo_5.45x39_fmj", "ammo_5.45x39_missing")
        current_rows = build_ammo_rows(
            selectable,
            active,
            entries_by_section=by_section,
            only_active=True,
        )
        self.assertEqual(
            [row.entry.section for row in current_rows],
            ["ammo_5.45x39_fmj", "ammo_5.45x39_missing"],
        )
        self.assertIn("• в оружии", current_rows[0].label)
        self.assertIn("5.45 FMJ", current_rows[0].label)
        self.assertEqual(
            current_rows[0].tooltip,
            "Патрон: [ammo_5.45x39_fmj]\n5.45 FMJ\nВ оружии: да",
        )

        all_rows = build_ammo_rows(
            selectable,
            active,
            entries_by_section=by_section,
            only_active=False,
        )
        sections = [row.entry.section for row in all_rows]
        self.assertIn("ammo_7.62x39_ap", sections)
        self.assertIn("ammo_5.45x39_missing", sections)
        self.assertNotIn("ammo_knife", sections)
        current = next(
            row
            for row in all_rows
            if row.entry.section == "ammo_5.45x39_fmj"
        )
        other = next(
            row
            for row in all_rows
            if row.entry.section == "ammo_7.62x39_ap"
        )
        self.assertIn("• в оружии", current.label)
        self.assertNotIn("• в оружии", other.label)
        self.assertIn("В оружии: нет", other.tooltip)


class WeaponAmmoUiTest(unittest.TestCase):
    def test_ammo_icon_mask_decodes_and_tints(self):
        icon = _ammo_icon(None)
        self.assertFalse(icon.isNull())
        pixmap = icon.pixmap(24, 24)
        self.assertFalse(pixmap.isNull())
        self.assertGreater(pixmap.width(), 0)

    def test_card_shows_ammo_button_only_for_weapon_and_before_scopes(self):
        calls = []
        window = ItemViewerWindow(
            has_scopes=lambda section: section == "wpn_abakan",
            on_open_scopes=lambda section: None,
            has_ammo=lambda section: section == "wpn_abakan",
            on_open_ammo=calls.append,
        )
        window.set_catalog(_catalog(), {})
        window.select_section("wpn_abakan")
        _app.processEvents()
        self.assertFalse(window.card.ammo_btn.isHidden())
        card_top = window.card.layout().itemAt(0).layout()
        self.assertLess(
            card_top.indexOf(window.card.ammo_btn),
            card_top.indexOf(window.card.scopes_btn),
        )
        window.card.ammo_btn.click()
        self.assertEqual(calls, ["wpn_abakan"])

        window.select_section("medkit")
        _app.processEvents()
        self.assertTrue(window.card.ammo_btn.isHidden())
        window.close()

    def test_ammo_window_adds_and_removes_selected_ammo(self):
        events = []
        window = WeaponAmmoWindow(
            base_section="wpn_abakan",
            get_image=lambda section: None,
            can_edit=lambda: True,
            on_add_ammo=lambda section: (
                events.append(("add", section)) or True
            ),
            on_remove_ammo=lambda section: (
                events.append(("remove", section)) or True
            ),
        )
        entries = _catalog().items
        by_section = {entry.section.lower(): entry for entry in entries}
        selectable = tuple(
            entry for entry in entries if is_selectable_ammo_entry(entry)
        )
        weapon = _weapon()
        active = weapon_ammo_sections(weapon)
        active_rows = build_ammo_rows(
            selectable,
            active,
            entries_by_section=by_section,
            only_active=True,
        )
        all_rows = build_ammo_rows(
            selectable,
            active,
            entries_by_section=by_section,
            only_active=False,
        )
        window.set_ammo_data(
            weapon.section,
            weapon,
            active,
            active_rows,
            all_rows,
        )
        self.assertEqual(window.model.rowCount(), 2)
        self.assertEqual(
            window.model.row_at(0).entry.section,
            "ammo_5.45x39_fmj",
        )
        self.assertTrue(window.select_section("ammo_5.45x39_ap"))
        self.assertTrue(window.remove_btn.isEnabled())
        self.assertFalse(window.add_btn.isEnabled())

        window.remove_btn.click()
        self.assertEqual(
            events,
            [("remove", "ammo_5.45x39_ap")],
        )
        # Пока правка в очереди, повторное действие заблокировано.
        self.assertFalse(window.remove_btn.isEnabled())

        window.set_ammo_data(
            weapon.section,
            weapon,
            active,
            active_rows,
            all_rows,
        )
        window.all_chk.setChecked(True)
        _app.processEvents()
        self.assertEqual(window.model.rowCount(), 3)
        self.assertTrue(window.select_section("ammo_7.62x39_ap"))
        self.assertTrue(window.add_btn.isEnabled())
        self.assertFalse(window.remove_btn.isEnabled())
        window.add_btn.click()
        self.assertEqual(
            events[-1],
            ("add", "ammo_7.62x39_ap"),
        )
        window.close()

    def test_ammo_window_reuses_image_and_shows_card_meta(self):
        image = QImage(16, 16, QImage.Format_ARGB32)
        image.fill(0xFF112233)
        weapon = _weapon("ammo_5.45x39_fmj")
        ammo = _ammo("ammo_5.45x39_fmj", "5.45 FMJ")
        window = WeaponAmmoWindow(
            base_section=weapon.section,
            get_image=lambda section: image if section == ammo.section else None,
            can_edit=lambda: True,
        )
        rows = build_ammo_rows(
            (ammo,),
            ("ammo_5.45x39_fmj",),
            entries_by_section={ammo.section: ammo},
            only_active=True,
        )
        window.set_ammo_data(
            weapon.section,
            weapon,
            ("ammo_5.45x39_fmj",),
            rows,
            rows,
        )
        self.assertIs(window._card_image(ammo.section), image)
        self.assertIsNone(window._card_image("missing"))
        self.assertIn("В оружии: да", window.card.meta_label.text())
        self.assertIn("Оружие: [wpn_abakan]", window.card.meta_label.text())
        window.close()


class _Ui:
    def __init__(self):
        self.windows = []
        self.tabs = []
        self.closed_windows = []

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
        pass

    def set_status(self, *args, **kwargs):
        pass

    def log(self, message):
        pass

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
        self.documents = _Documents()
        self.projects = self.ui
        self.items = SimpleNamespace()
        self.paths = SimpleNamespace(
            key=lambda value: str(Path(value)).lower(),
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


class FeatureWeaponAmmoTest(unittest.TestCase):
    def setUp(self):
        self.ctx = _Ctx()
        self.feature = make_viewer_feature(self.ctx, _Session())
        self.feature._tab_id = "base.resolved:system.ltx"
        self.feature._install_catalog_index(_catalog())
        self.feature._images = {}
        self.feature._window = SimpleNamespace(
            set_catalog=lambda *args: None,
            set_refresh_pending=lambda *args: None,
            entry_for_section=lambda section: (
                _weapon()
                if str(section).lower() == "wpn_abakan"
                else None
            ),
            card=None,
        )
        self.edits = []

    def tearDown(self):
        self.feature.close()

    def test_weapon_ammo_detection_uses_canonical_entry(self):
        self.assertTrue(self.feature._has_weapon_ammo("wpn_abakan"))
        self.assertFalse(self.feature._has_weapon_ammo("medkit"))
        self.assertFalse(self.feature._has_weapon_ammo("wpn_knife"))
        self.assertFalse(self.feature._has_weapon_ammo("acog"))
        self.assertFalse(
            self.feature._has_weapon_ammo("ammo_5.45x39_fmj")
        )

    def test_open_ammo_window_reuses_one_window_per_weapon(self):
        self.assertTrue(
            self.feature._open_weapon_ammo(
                self.feature._tab_id,
                "wpn_abakan",
            )
        )
        first = self.ctx.ui.windows[-1][1]
        self.assertIsInstance(first, WeaponAmmoWindow)
        self.assertTrue(
            self.feature._open_weapon_ammo(
                self.feature._tab_id,
                "wpn_abakan",
            )
        )
        second = self.ctx.ui.windows[-1][1]
        self.assertIs(first, second)
        self.assertEqual(
            self.ctx.ui.windows[-1][0].key,
            "item_browser.weapon_ammo:wpn_abakan",
        )
        self.assertEqual(len(self.ctx.ui.windows), 2)
        self.assertEqual(first.model.rowCount(), 2)
        first.close()

    def test_add_and_remove_write_ammo_class_and_refresh_window(self):
        self.feature._apply_field = lambda tab_id, section, key, value: (
            self.edits.append((tab_id, section, key, value)) or True
        )
        self.assertTrue(
            self.feature._open_weapon_ammo(
                self.feature._tab_id,
                "wpn_abakan",
            )
        )
        window = self.ctx.ui.windows[-1][1]
        window.all_chk.setChecked(True)
        _app.processEvents()
        self.assertTrue(window.select_section("ammo_7.62x39_ap"))
        window.add_btn.click()
        self.assertEqual(
            self.edits[-1],
            (
                self.feature._tab_id,
                "wpn_abakan",
                "ammo_class",
                "ammo_5.45x39_fmj, ammo_5.45x39_ap, ammo_7.62x39_ap",
            ),
        )

        updated = _weapon(
            "ammo_5.45x39_fmj, ammo_5.45x39_ap, ammo_7.62x39_ap"
        )
        self.feature._apply_entry_refresh(
            self.feature._tab_id,
            "wpn_abakan",
            updated,
        )
        self.assertEqual(window.model.rowCount(), 3)
        self.assertTrue(window.select_section("ammo_5.45x39_ap"))
        window.remove_btn.click()
        self.assertEqual(
            self.edits[-1],
            (
                self.feature._tab_id,
                "wpn_abakan",
                "ammo_class",
                "ammo_5.45x39_fmj, ammo_7.62x39_ap",
            ),
        )
        window.close()

    def test_ammo_card_edits_ammo_section_fields(self):
        edits = []
        self.feature._apply_field = lambda tab_id, section, key, value: (
            edits.append((tab_id, section, key, value)) or True
        )
        self.assertTrue(
            self.feature._open_weapon_ammo(
                self.feature._tab_id,
                "wpn_abakan",
            )
        )
        window = self.ctx.ui.windows[-1][1]
        self.assertTrue(window.select_section("ammo_5.45x39_fmj"))
        _app.processEvents()
        table = window.card.fields_table
        row = next(
            index
            for index in range(table.rowCount())
            if table.item(index, 0).text() == "cost"
        )
        item = table.item(row, 1)
        self.assertTrue(bool(item.flags() & Qt.ItemIsEditable))
        item.setText("25")
        self.assertEqual(
            edits,
            [
                (
                    self.feature._tab_id,
                    "ammo_5.45x39_fmj",
                    "cost",
                    "25",
                )
            ],
        )
        window.close()

    def test_ammo_image_reuses_loaded_catalog_images(self):
        image = QImage(8, 8, QImage.Format_ARGB32)
        image.fill(0xFF223344)
        self.feature._images = {"ammo_5.45x39_fmj": image}
        self.assertIs(
            self.feature._ammo_image_for("ammo_5.45x39_fmj"),
            image,
        )
        self.assertIsNone(self.feature._ammo_image_for("missing"))

    def test_card_tab_shows_ammo_button_for_weapon(self):
        self.feature.open_card(
            self.feature._tab_id,
            "wpn_abakan",
        )
        _spec, card = self.ctx.ui.tabs[-1]
        self.assertFalse(card.ammo_btn.isHidden())
        card_top = card.layout().itemAt(0).layout()
        self.assertLess(
            card_top.indexOf(card.ammo_btn),
            card_top.indexOf(card.open_doc_btn),
        )
        self.feature.open_card(
            self.feature._tab_id,
            "medkit",
        )
        _spec, medkit_card = self.ctx.ui.tabs[-1]
        self.assertTrue(medkit_card.ammo_btn.isHidden())
        self.feature.open_card(
            self.feature._tab_id,
            "acog",
        )
        _spec, scope_card = self.ctx.ui.tabs[-1]
        self.assertTrue(scope_card.ammo_btn.isHidden())


if __name__ == "__main__":
    unittest.main()
