# -*- coding: utf-8 -*-
"""UI death_loot: отсутствующая в system.ltx секция красится accent_red."""

import unittest

from tests.support import SRC  # noqa: F401
from tests.qt_support import qapp

from PyQt5.QtCore import QSize, Qt
from PyQt5.QtGui import QPalette
from PyQt5.QtWidgets import QLabel, QLineEdit, QPushButton, QWidget

from sdk.features.documents import (
    ResolvedImpactEntry,
    ResolvedImpactReport,
    ResolvedSection,
    ResolvedSectionValue,
)
from modules.death_loot.domain import build_loot_model
from modules.death_loot.window import (
    AddItemDialog,
    DeathLootWindow,
    PickerItem,
)

_app = qapp()


def _preview_provider(
    candidate_names=None,
    *,
    entries=None,
    error=None,
    report_error="",
):
    calls = []

    def provider(section_name, key, chance_text, callback):
        calls.append((section_name, key, chance_text))
        if error is not None:
            callback(None, error)
            return True
        if entries is not None:
            built = tuple(entries)
        else:
            names = candidate_names or (section_name,)
            built = []
            for name in names:
                is_target = name.lower() == section_name.lower()
                built.append(
                    ResolvedImpactEntry(
                        section=name,
                        key=key,
                        action="set",
                        old_value=None,
                        new_value=None if is_target else chance_text,
                        kind="direct" if is_target else "new_inherited",
                        target=is_target,
                    )
                )
        report = ResolvedImpactReport(
            tab_id="test",
            mode="propagate_children",
            entries=built,
            needs_decision=False,
            error=report_error,
        )
        callback(report, None)
        return True

    provider.calls = calls
    return provider


class DeathLootMissingSectionColorTest(unittest.TestCase):
    def test_missing_section_id_is_accent_red(self):
        sections = (
            ResolvedSection(
                name="base",
                values=(
                    ResolvedSectionValue(
                        "bandage",
                        "0.05",
                        "base",
                        chain=("base",),
                    ),
                    ResolvedSectionValue(
                        "drug_coagulant__1",
                        "0.05",
                        "base",
                        chain=("base",),
                    ),
                    ResolvedSectionValue(
                        "ghost_item__1",
                        "0.05",
                        "base",
                        chain=("base",),
                    ),
                ),
            ),
        )
        model = build_loot_model(sections)
        window = DeathLootWindow(
            theme_color=lambda name, fallback=None: (
                "#3592E4" if name == "accent" else fallback
            ),
        )
        window.set_catalog(
            (
                PickerItem("bandage", "Bandage", "i_food"),
                PickerItem(
                    "drug_coagulant",
                    "Коагулант",
                    "i_medical",
                    max_uses=5,
                ),
            ),
            {},
            ("base", "bandage", "drug_coagulant"),
        )
        window.set_model(model)
        window._show_table_view()
        labels = {
            label.text(): label
            for label in window.findChildren(QLabel)
        }
        self.assertIn("ghost_item__1", labels)
        self.assertIn("#3592E4", labels["ghost_item__1"].styleSheet())
        self.assertIn("Коагулант", labels)
        self.assertNotIn("#3592E4", labels["Коагулант"].styleSheet())
        # bandage — предмет каталога, отображается именем, не ID секции.
        self.assertIn("Bandage", labels)
        self.assertNotIn("#3592E4", labels["Bandage"].styleSheet())
        uses_fields = [
            field
            for field in window.findChildren(QLineEdit)
            if "использований" in field.toolTip().lower()
        ]
        self.assertEqual(len(uses_fields), 1)
        self.assertEqual(uses_fields[0].text(), "1")
        window.close()


class DeathLootViewButtonsTest(unittest.TestCase):
    def test_view_buttons_are_icon_only_like_item_browser(self):
        window = DeathLootWindow(
            theme_color=lambda name, fallback=None: (
                "#BCBFBC" if name == "text" else fallback
            ),
        )
        for button, tooltip in (
            (window.icons_btn, "Обычные значки"),
            (window.table_btn, "Таблица"),
        ):
            self.assertEqual(button.toolButtonStyle(), Qt.ToolButtonIconOnly)
            self.assertTrue(button.autoRaise())
            self.assertEqual(button.iconSize(), QSize(20, 20))
            self.assertFalse(button.icon().isNull())
            self.assertEqual(button.toolTip(), tooltip)
        window.close()


class DeathLootGroupHeaderTest(unittest.TestCase):
    def test_group_headers_are_underlined_and_named(self):
        sections = (
            ResolvedSection(
                name="base",
                values=(
                    ResolvedSectionValue(
                        "bandage",
                        "0.05",
                        "base",
                        chain=("base",),
                    ),
                ),
            ),
            ResolvedSection(
                name="army",
                values=(
                    ResolvedSectionValue(
                        "bandage",
                        "0.05",
                        "army",
                        chain=("army",),
                    ),
                ),
            ),
            ResolvedSection(
                name="item_count",
                values=(
                    ResolvedSectionValue(
                        "bandage",
                        "1, 1",
                        "item_count",
                    ),
                ),
            ),
        )
        window = DeathLootWindow(
            theme_color=lambda name, fallback=None: (
                "#FFFFFF" if name == "text_bright" else fallback
            ),
        )
        window.set_catalog((), {}, ("base", "bandage", "army"))
        window.set_model(build_loot_model(sections))
        headers = [
            window.section_list.item(index)
            for index in range(window.section_list.count())
            if not str(
                window.section_list.item(index).data(Qt.UserRole) or ""
            )
        ]
        self.assertEqual(
            [item.text() for item in headers],
            ["Базовые секции", "Лут-секции", "Служебные секции"],
        )
        for item in headers:
            self.assertTrue(item.font().bold())
            self.assertTrue(item.font().underline())
            self.assertEqual(
                item.foreground().color().name().upper(),
                "#FFFFFF",
            )
        window.close()


class DeathLootGlobalSearchModeTest(unittest.TestCase):
    def test_global_mode_uses_callback_and_shows_section_column(self):
        from modules.death_loot.domain import search_loot_model

        model = build_loot_model(
            (
                ResolvedSection(
                    name="base",
                    values=(
                        ResolvedSectionValue(
                            "bandage",
                            "0.05",
                            "base",
                            chain=("base",),
                        ),
                    ),
                ),
                ResolvedSection(
                    name="army",
                    parents=("base",),
                    values=(
                        ResolvedSectionValue(
                            "bandage",
                            "0.05",
                            "base",
                            "base",
                            ("base",),
                        ),
                    ),
                ),
            )
        )
        calls = []
        window = DeathLootWindow(
            on_global_search=lambda query, kinds: calls.append(
                (query, kinds)
            )
        )
        window.set_catalog(
            (PickerItem("bandage", "Бинт", "i_medical"),),
            {},
            ("base", "army", "bandage"),
        )
        window.set_model(model)
        global_index = window.search_mode_combo.findData("global")
        window.search_mode_combo.setCurrentIndex(global_index)
        window.item_search.setText("бинт")
        window._apply_filter()
        self.assertEqual(calls[-1][0], "бинт")
        results = search_loot_model(
            model,
            (("bandage", "Бинт", "i_medical", 0),),
            "бинт",
            (),
            ("base", "army", "bandage"),
        )
        window.set_search_results("бинт", results)
        self.assertEqual(window.results_model.rowCount(), len(results))
        self.assertEqual(
            window.results_model.data(
                window.results_model.index(0, 1)
            ),
            results[0].section,
        )
        self.assertEqual(
            window.results_model.data(
                window.results_model.index(0, 0)
            ),
            "Бинт",
        )
        first = results[0]
        window._open_search_result(window.results_model.index(0, 0))
        self.assertEqual(
            window.search_mode_combo.currentData(),
            "section",
        )
        self.assertEqual(
            window.selected_section_name(),
            first.section,
        )
        window.close()

    def test_results_context_menu_copies_section_name(self):
        from unittest.mock import patch
        from PyQt5.QtCore import QPoint

        model = build_loot_model(
            (
                ResolvedSection(
                    name="base",
                    values=(
                        ResolvedSectionValue(
                            "bandage",
                            "0.05",
                            "base",
                            chain=("base",),
                        ),
                    ),
                ),
            )
        )
        copied = []
        window = DeathLootWindow(on_copy_text=copied.append)
        window.set_catalog(
            (PickerItem("bandage", "Бинт", "i_medical"),),
            {},
            ("base", "bandage"),
        )
        window.set_model(model)
        window.search_mode_combo.setCurrentIndex(
            window.search_mode_combo.findData("global")
        )
        from modules.death_loot.domain import search_loot_model

        results = search_loot_model(
            model,
            (("bandage", "Бинт", "i_medical", 0),),
            "бинт",
            (),
            ("base", "bandage"),
        )
        window.set_search_results("бинт", results)
        # Ставим курсор на первую строку результатов.
        window.show()
        _app.processEvents()
        index = window.results_model.index(0, 0)
        rect = window.results_view.visualRect(index)
        with patch(
            "modules.death_loot.window.QMenu.exec_",
            lambda menu, _pos: menu.actions()[0].trigger(),
        ):
            window._results_context_menu(rect.center())
        self.assertEqual(copied, ["base"])
        window.close()


class AddItemDialogTest(unittest.TestCase):
    def test_add_dialog_parameters_and_section_preview(self):
        model = build_loot_model(
            (
                ResolvedSection(
                    name="base",
                    values=(
                        ResolvedSectionValue(
                            "bandage",
                            "0.05",
                            "base",
                            chain=("base",),
                        ),
                    ),
                ),
                ResolvedSection(
                    name="army",
                    parents=("base",),
                    values=(
                        ResolvedSectionValue(
                            "bandage",
                            "0.05",
                            "base",
                            "base",
                            ("base",),
                        ),
                    ),
                ),
                ResolvedSection(name="item_count", values=()),
                ResolvedSection(name="clean_body", values=()),
            )
        )
        provider = _preview_provider(("base", "army"))
        dialog = AddItemDialog(
            None,
            PickerItem(
                "drug_coagulant",
                "Коагулант",
                "i_medical",
                max_uses=5,
            ),
            "base",
            model,
            preview_add_item=provider,
        )
        preview_texts = [
            dialog.preview_list.item(index).text()
            for index in range(dialog.preview_list.count())
        ]
        self.assertIn("[base] — 1.0", preview_texts)
        self.assertIn("[army] — 1.0", preview_texts)
        self.assertEqual(dialog.uses_edit.text(), "5")
        dialog.chance_edit.setText("0.5")
        dialog.uses_edit.setText("3")
        dialog._update_preview()
        self.assertEqual(provider.calls[-1], ("base", "drug_coagulant__3", "0.5"))
        preview_texts = [
            dialog.preview_list.item(index).text()
            for index in range(dialog.preview_list.count())
        ]
        self.assertIn("[base] — 0.5", preview_texts)
        self.assertIn("[army] — 0.5", preview_texts)
        dialog._accept_clicked()
        self.assertEqual(
            dialog.values(),
            ("drug_coagulant", "0.5", "1, 1", 3, ()),
        )
        dialog.close()

    def test_add_dialog_search_and_section_exclusions(self):
        model = build_loot_model(
            (
                ResolvedSection(
                    name="base",
                    values=(
                        ResolvedSectionValue(
                            "bandage",
                            "0.05",
                            "base",
                            chain=("base",),
                        ),
                    ),
                ),
                ResolvedSection(
                    name="army",
                    parents=("base",),
                    values=(
                        ResolvedSectionValue(
                            "bandage",
                            "0.05",
                            "base",
                            "base",
                            ("base",),
                        ),
                    ),
                ),
                ResolvedSection(
                    name="stalker",
                    parents=("base",),
                    values=(
                        ResolvedSectionValue(
                            "bandage",
                            "0.05",
                            "base",
                            "base",
                            ("base",),
                        ),
                    ),
                ),
                ResolvedSection(name="item_count", values=()),
                ResolvedSection(name="clean_body", values=()),
            )
        )
        provider = _preview_provider(("base", "army", "stalker"))
        dialog = AddItemDialog(
            None,
            PickerItem("new_item", "Новый предмет", "i_medical"),
            "base",
            model,
            preview_add_item=provider,
        )
        self.assertEqual(dialog.preview_list.count(), 3)
        dialog.section_search.setText("army")
        self.assertEqual(dialog.preview_list.count(), 1)
        self.assertIn("[army]", dialog.preview_list.item(0).text())
        dialog.section_search.setText("")
        self.assertEqual(dialog.preview_list.count(), 3)

        # Клик по наследнику исключает только его; цель не исключается.
        by_low = {
            dialog.preview_list.item(index).data(Qt.UserRole): index
            for index in range(dialog.preview_list.count())
        }
        army = dialog.preview_list.item(by_low["army"])
        base = dialog.preview_list.item(by_low["base"])
        dialog._on_section_clicked(base)
        self.assertEqual(base.checkState(), Qt.Checked)
        dialog._on_section_clicked(army)
        army = dialog.preview_list.item(by_low["army"])
        self.assertEqual(army.checkState(), Qt.Unchecked)
        self.assertIn("не добавлять", army.text())
        self.assertIn("исключено 1", dialog.preview_title.text())
        dialog._on_section_clicked(army)
        army = dialog.preview_list.item(by_low["army"])
        self.assertEqual(army.checkState(), Qt.Checked)

        # Кнопка исключает все секции, кроме назначения.
        dialog.no_others_btn.click()
        self.assertTrue(dialog.no_others_btn.isChecked())
        self.assertEqual(
            dialog.no_others_btn.text(),
            "Добавить во все секции",
        )
        states = {
            dialog.preview_list.item(index).data(Qt.UserRole):
            dialog.preview_list.item(index).checkState()
            for index in range(dialog.preview_list.count())
        }
        self.assertEqual(
            states,
            {
                "base": Qt.Checked,
                "army": Qt.Unchecked,
                "stalker": Qt.Unchecked,
            },
        )
        dialog._accept_clicked()
        self.assertEqual(
            dialog.values(),
            ("new_item", "1.0", "1, 1", None, ("army", "stalker")),
        )
        dialog.no_others_btn.click()
        self.assertFalse(dialog.no_others_btn.isChecked())
        self.assertEqual(
            dialog.no_others_btn.text(),
            "Не добавлять в другие секции",
        )
        states = {
            dialog.preview_list.item(index).data(Qt.UserRole):
            dialog.preview_list.item(index).checkState()
            for index in range(dialog.preview_list.count())
        }
        self.assertEqual(
            states,
            {
                "base": Qt.Checked,
                "army": Qt.Checked,
                "stalker": Qt.Checked,
            },
        )
        dialog.close()

    def test_add_dialog_filters_report_entries_and_target_first(self):
        model = build_loot_model(
            (
                ResolvedSection(name="base", values=()),
                ResolvedSection(name="army", parents=("base",), values=()),
                ResolvedSection(name="stalker", parents=("base",), values=()),
            )
        )
        key = "new_item"
        entries = (
            ResolvedImpactEntry(
                section="army",
                key=key,
                action="set",
                old_value="0.2",
                new_value="0.2",
                kind="local_override",
            ),
            ResolvedImpactEntry(
                section="stalker",
                key=key,
                action="set",
                old_value="0.1",
                new_value="0.1",
                kind="unchanged",
            ),
            ResolvedImpactEntry(
                section="other",
                key=key,
                action="set",
                old_value=None,
                new_value="0.5",
                kind="inherited",
            ),
            ResolvedImpactEntry(
                section="base",
                key=key,
                action="set",
                old_value=None,
                new_value="0.5",
                kind="direct",
                target=True,
            ),
        )
        provider = _preview_provider(entries=entries)
        dialog = AddItemDialog(
            None,
            PickerItem("new_item", "Новый предмет", "i_medical"),
            "base",
            model,
            preview_add_item=provider,
        )
        names = [
            dialog.preview_list.item(index).data(Qt.UserRole)
            for index in range(dialog.preview_list.count())
        ]
        self.assertEqual(names, ["base", "other"])
        self.assertIn(
            "[base] — 0.5",
            dialog.preview_list.item(0).text(),
        )
        dialog.close()

    def test_add_dialog_reports_platform_error_without_cascade(self):
        model = build_loot_model(
            (
                ResolvedSection(name="base", values=()),
                ResolvedSection(name="army", parents=("base",), values=()),
            )
        )
        dialog = AddItemDialog(
            None,
            PickerItem("new_item", "Новый предмет", "i_medical"),
            "base",
            model,
            preview_add_item=_preview_provider(
                report_error="Модель секций недоступна",
            ),
        )
        self.assertEqual(dialog.preview_list.count(), 1)
        self.assertIn(
            "Модель секций недоступна",
            dialog.preview_list.item(0).text(),
        )
        self.assertEqual(dialog._candidates, ())
        dialog.close()

        dialog = AddItemDialog(
            None,
            PickerItem("new_item", "Новый предмет", "i_medical"),
            "base",
            model,
            preview_add_item=_preview_provider(error="Ошибка анализа"),
        )
        self.assertEqual(dialog.preview_list.count(), 1)
        self.assertIn("Ошибка анализа", dialog.preview_list.item(0).text())
        self.assertEqual(dialog._candidates, ())
        dialog.close()

    def test_add_dialog_ignores_stale_callbacks_and_close(self):
        model = build_loot_model(
            (
                ResolvedSection(name="base", values=()),
                ResolvedSection(name="army", parents=("base",), values=()),
            )
        )
        callbacks = []

        def provider(section_name, key, chance_text, callback):
            callbacks.append((chance_text, callback))
            return True

        dialog = AddItemDialog(
            None,
            PickerItem("new_item", "Новый предмет", "i_medical"),
            "base",
            model,
            preview_add_item=provider,
        )
        dialog.chance_edit.setText("0.5")
        self.assertEqual([text for text, _cb in callbacks], ["1.0", "0.5"])

        def report(value):
            return ResolvedImpactReport(
                tab_id="test",
                mode="propagate_children",
                entries=(
                    ResolvedImpactEntry(
                        section="base",
                        key="new_item",
                        action="set",
                        old_value=None,
                        new_value=value,
                        kind="direct",
                        target=True,
                    ),
                ),
                error="",
            )

        callbacks[0][1](report("0.1"), None)
        texts = [
            dialog.preview_list.item(index).text()
            for index in range(dialog.preview_list.count())
        ]
        self.assertFalse(any("0.1" in text for text in texts))
        callbacks[1][1](report("0.5"), None)
        texts = [
            dialog.preview_list.item(index).text()
            for index in range(dialog.preview_list.count())
        ]
        self.assertIn("[base] — 0.5", texts)
        dialog.close()
        callbacks[0][1](report("0.1"), None)
        callbacks[1][1](report("0.5"), None)

    def test_icon_tiles_have_equal_height(self):
        model = build_loot_model(
            (
                ResolvedSection(
                    name="base",
                    values=(
                        ResolvedSectionValue(
                            "bandage",
                            "0.05",
                            "base",
                            chain=("base",),
                        ),
                        ResolvedSectionValue(
                            "drug_coagulant__1",
                            "0.05",
                            "base",
                            chain=("base",),
                        ),
                    ),
                ),
            )
        )
        window = DeathLootWindow()
        window.set_catalog(
            (
                PickerItem("bandage", "Бинт", "i_medical"),
                PickerItem(
                    "drug_coagulant",
                    "Коагулант",
                    "i_medical",
                    max_uses=5,
                ),
            ),
            {},
            ("base", "bandage", "drug_coagulant"),
        )
        window.set_model(model)
        window.showNormal()
        window.resize(1200, 800)
        _app.processEvents()
        heights = {tile.height() for tile in window._tiles}
        self.assertEqual(len(heights), 1)
        badge_tops = set()
        for tile in window._tiles:
            badge = tile.findChild(QPushButton)
            self.assertIsNotNone(badge)
            badge_tops.add(badge.geometry().top())
            others = [
                child
                for child in tile.findChildren(
                    QWidget,
                    options=Qt.FindDirectChildrenOnly,
                )
                if child is not badge
            ]
            last_bottom = max(
                child.geometry().bottom() for child in others
            )
            self.assertLessEqual(
                badge.geometry().top() - last_bottom,
                20,
            )
        self.assertEqual(len(badge_tops), 1)
        window.close()

    def test_icon_rows_use_their_own_max_height(self):
        values = []
        items = []
        for index in range(24):
            item_id = "item_%02d" % index
            name = "Предмет %02d" % index
            if index == 23:
                name = (
                    "Очень длинное название предмета, которое занимает "
                    "несколько строк на карточке"
                )
            values.append(
                ResolvedSectionValue(
                    item_id,
                    "0.05",
                    "base",
                    chain=("base",),
                )
            )
            items.append(PickerItem(item_id, name, "i_medical"))
        model = build_loot_model(
            (ResolvedSection(name="base", values=tuple(values)),)
        )
        window = DeathLootWindow()
        window.set_catalog(
            tuple(items),
            {},
            ("base",) + tuple(item.section for item in items),
        )
        window.set_model(model)
        window.showNormal()
        window.resize(1400, 900)
        _app.processEvents()
        columns = max(
            1,
            window.icons_scroll.viewport().width() // 220,
        )
        self.assertGreaterEqual(columns, 2)
        self.assertGreater(len(window._tiles), columns)
        row_heights = []
        for start in range(0, len(window._tiles), columns):
            row = window._tiles[start:start + columns]
            heights = {tile.height() for tile in row}
            self.assertEqual(len(heights), 1)
            row_heights.append(row[0].height())
        self.assertGreater(len(set(row_heights)), 1)
        for tile in window._tiles:
            badge = tile.findChild(QPushButton)
            self.assertIsNotNone(badge)
            others = [
                child
                for child in tile.findChildren(
                    QWidget,
                    options=Qt.FindDirectChildrenOnly,
                )
                if child is not badge
            ]
            last_bottom = max(
                child.geometry().bottom() for child in others
            )
            gap = badge.geometry().top() - last_bottom
            self.assertLessEqual(gap, 20)
        window.close()


class DeathLootBadgeOriginTest(unittest.TestCase):
    def test_inherited_badge_leads_to_source_section(self):
        model = build_loot_model(
            (
                ResolvedSection(
                    name="base",
                    values=(
                        ResolvedSectionValue(
                            "rasp_tool__1",
                            "0.005",
                            "base",
                            chain=("base",),
                        ),
                    ),
                ),
                ResolvedSection(
                    name="base_experienced",
                    parents=("base",),
                    values=(
                        ResolvedSectionValue(
                            "rasp_tool__1",
                            "0.007",
                            "base_experienced",
                            "",
                            ("base", "base_experienced"),
                        ),
                    ),
                ),
                ResolvedSection(
                    name="army_master",
                    parents=("base", "base_experienced"),
                    values=(
                        ResolvedSectionValue(
                            "rasp_tool__1",
                            "0.007",
                            "base_experienced",
                            "base_experienced",
                            ("base", "base_experienced"),
                        ),
                    ),
                ),
                ResolvedSection(
                    name="army_legend",
                    parents=("army_master",),
                    values=(
                        ResolvedSectionValue(
                            "rasp_tool__1",
                            "0.007",
                            "base_experienced",
                            "army_master",
                            ("base", "base_experienced"),
                        ),
                    ),
                ),
            )
        )
        window = DeathLootWindow()
        window.set_catalog(
            (),
            {},
            (
                "base",
                "base_experienced",
                "army_master",
                "army_legend",
            ),
        )
        window.set_model(model)
        window._show_table_view()
        window.select_section("army_legend")
        _app.processEvents()
        badges = [
            button
            for button in window.findChildren(QPushButton)
            if button.toolTip().startswith("Источник:")
        ]
        self.assertEqual(len(badges), 1)
        badge = badges[0]
        self.assertIn("base_experienced", badge.text())
        self.assertIn(
            "Через родителя: army_master",
            badge.toolTip(),
        )
        badge.click()
        self.assertEqual(
            window.selected_section_name(),
            "base_experienced",
        )
        window.close()


class DeathLootCopySectionMenuTest(unittest.TestCase):
    def test_copy_item_and_loot_section_names(self):
        from unittest.mock import patch
        from PyQt5.QtCore import QPoint
        from PyQt5.QtWidgets import QWidget

        copied = []
        window = DeathLootWindow(on_copy_text=copied.append)
        window.set_catalog((), {}, ("base", "drug_coagulant"))
        window.set_model(
            build_loot_model(
                (
                    ResolvedSection(
                        name="base",
                        values=(
                            ResolvedSectionValue(
                                "drug_coagulant__1",
                                "0.05",
                                "base",
                                chain=("base",),
                            ),
                        ),
                    ),
                )
            )
        )
        widget = QWidget()
        with patch(
            "modules.death_loot.window.QMenu.exec_",
            lambda menu, _pos: menu.actions()[0].trigger(),
        ):
            window._context_menu(
                widget,
                QPoint(0, 0),
                "base",
                "drug_coagulant__1",
            )
        self.assertEqual(copied, ["drug_coagulant__1"])

        item = None
        for index in range(window.section_list.count()):
            candidate = window.section_list.item(index)
            if candidate.data(Qt.UserRole) == "base":
                item = candidate
                break
        self.assertIsNotNone(item)
        window.section_list.setCurrentItem(item)
        rect = window.section_list.visualItemRect(item)
        with patch(
            "modules.death_loot.window.QMenu.exec_",
            lambda menu, _pos: menu.actions()[0].trigger(),
        ):
            window._section_context_menu(rect.center())
        self.assertEqual(copied, ["drug_coagulant__1", "base"])
        window.close()


class DeathLootAlphabeticalOrderTest(unittest.TestCase):
    def test_items_are_sorted_by_display_name(self):
        sections = (
            ResolvedSection(
                name="base",
                values=(
                    ResolvedSectionValue(
                        "item_z",
                        "0.05",
                        "base",
                        chain=("base",),
                    ),
                    ResolvedSectionValue(
                        "item_a",
                        "0.05",
                        "base",
                        chain=("base",),
                    ),
                    ResolvedSectionValue(
                        "item_b",
                        "0.05",
                        "base",
                        chain=("base",),
                    ),
                ),
            ),
        )
        window = DeathLootWindow()
        window.set_catalog(
            (
                PickerItem("item_z", "Яблоко", "i_food"),
                PickerItem("item_a", "Арбуз", "i_food"),
                PickerItem("item_b", "Банан", "i_food"),
            ),
            {},
            ("base", "item_z", "item_a", "item_b"),
        )
        window.set_model(build_loot_model(sections))
        self.assertNotIn("загрузка", window.info_label.text().lower())
        self.assertIn("загружено", window.info_label.text().lower())
        window.select_section("base")
        self.assertEqual(
            [
                window._entry_display_name(entry.item_id)
                for entry in window._visible_entries
            ],
            ["Арбуз", "Банан", "Яблоко"],
        )
        window._show_table_view()
        row_texts = [
            [
                label.text()
                for label in row.findChildren(QLabel)
            ]
            for row in window._table_rows
        ]
        self.assertEqual(
            [texts[0] for texts in row_texts],
            ["Арбуз", "Банан", "Яблоко"],
        )
        window.close()


class DeathLootHeaderLinksTest(unittest.TestCase):
    def test_children_are_clickable_links(self):
        sections = (
            ResolvedSection(
                name="base",
                values=(
                    ResolvedSectionValue(
                        "bandage",
                        "0.05",
                        "base",
                        chain=("base",),
                    ),
                ),
            ),
            ResolvedSection(
                name="child",
                parents=("base",),
                values=(
                    ResolvedSectionValue(
                        "bandage",
                        "0.05",
                        "base",
                        "base",
                        ("base",),
                    ),
                ),
            ),
        )
        window = DeathLootWindow()
        window.set_catalog((), {}, ("base", "bandage"))
        window.set_model(build_loot_model(sections))
        window.select_section("base")
        header = window.section_header.text()
        self.assertIn('<a href="sec:child">child</a>', header)
        self.assertIn("наследники (1)", header)
        window._on_header_link("sec:child")
        self.assertEqual(window.selected_section_name(), "child")
        window.close()

    def test_header_links_use_lilac_theme_token(self):
        sections = (
            ResolvedSection(
                name="base",
                values=(
                    ResolvedSectionValue(
                        "bandage",
                        "0.05",
                        "base",
                        chain=("base",),
                    ),
                ),
            ),
            ResolvedSection(
                name="child",
                parents=("base",),
                values=(),
            ),
        )
        window = DeathLootWindow(
            theme_color=lambda name, fallback=None: (
                "#C586C0" if name == "link" else fallback
            ),
        )
        window.set_catalog((), {}, ("base",))
        window.set_model(build_loot_model(sections))
        window.select_section("base")
        header = window.section_header.text()
        self.assertIn("#C586C0", header)
        self.assertIn("text-decoration: none", header)
        self.assertEqual(
            window.section_header.palette().color(QPalette.Link).name().upper(),
            "#C586C0",
        )
        window.close()


if __name__ == "__main__":
    unittest.main()
