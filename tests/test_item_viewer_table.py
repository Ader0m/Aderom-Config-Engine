# -*- coding: utf-8 -*-
"""Альтернативный табличный вид окна просмотра предметов."""

import unittest
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QContextMenuEvent, QPalette
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QAbstractItemView, QApplication
from tests.qt_support import qapp
from sdk.features.items import ItemCatalog, ItemEntry, ItemField
from modules.item_browser.item_viewer import (
    ItemViewerWindow,
    _pin_icon,
    _view_mode_icon,
)

_app = qapp()


def _item(section, kind, fields):
    values = [
        ItemField("kind", kind),
        ItemField("inv_name", "name_%s" % section),
        ItemField("description", "desc_%s" % section),
    ]
    values.extend(fields)
    return ItemEntry(
        section=section,
        fields=tuple(values),
        name_text="Name %s" % section,
        description_text="Desc %s" % section,
    )


def _catalog():
    return ItemCatalog(
        items=(
            _item(
                "food_a",
                "i_food",
                (
                    ItemField("cost", "10"),
                    ItemField("Zeta", "z"),
                    ItemField("inv_name_short", "short_a"),
                ),
            ),
            _item(
                "food_b",
                "i_food",
                (
                    ItemField("cost", "20"),
                    ItemField("alpha", "a"),
                ),
            ),
            _item(
                "gun_a",
                "w_rifle",
                (
                    ItemField("alpha", "gun_alpha"),
                    ItemField("cost", "1000"),
                ),
            ),
        )
    )


class ItemViewerTableTest(unittest.TestCase):
    def setUp(self):
        self.window = ItemViewerWindow()
        self.window.set_catalog(_catalog(), {})
        self.addCleanup(self.window.close)

    def test_two_view_buttons_and_default_icons_view(self):
        self.assertTrue(self.window.icons_view_btn.isChecked())
        self.assertFalse(self.window.table_view_btn.isChecked())
        self.assertEqual(self.window.icons_view_btn.text(), "Обычные значки")
        self.assertEqual(self.window.table_view_btn.text(), "Таблица")
        self.assertFalse(self.window.icons_view_btn.icon().isNull())
        self.assertFalse(self.window.table_view_btn.icon().isNull())
        self.assertEqual(self.window.view_stack.currentIndex(), 0)
        # Переключатель формата — в правом верхнем углу.
        self.assertIsNotNone(self.window.view_bar.itemAt(0).spacerItem())
        self.assertGreater(
            self.window.view_bar.indexOf(self.window.icons_view_btn),
            0,
        )
        self.assertGreater(
            self.window.view_bar.indexOf(self.window.table_view_btn),
            self.window.view_bar.indexOf(self.window.icons_view_btn),
        )
        self.assertEqual(self.window._filter_timer.interval(), 200)
        self.assertEqual(self.window._filter_timer.isSingleShot(), True)

        self.window.table_view_btn.click()
        _app.processEvents()
        self.assertTrue(self.window.table_view_btn.isChecked())
        self.assertFalse(self.window.icons_view_btn.isChecked())
        self.assertEqual(self.window.view_stack.currentIndex(), 1)
        self.assertIsNotNone(self.window.table_view.model())

        self.window.icons_view_btn.click()
        _app.processEvents()
        self.assertTrue(self.window.icons_view_btn.isChecked())
        self.assertEqual(self.window.view_stack.currentIndex(), 0)

    def test_table_columns_and_values_exclude_name_and_description(self):
        self.window.table_view_btn.click()
        _app.processEvents()
        model = self.window.table_model
        headers = [
            model.headerData(column, Qt.Horizontal)
            for column in range(model.columnCount())
        ]
        self.assertEqual(
            headers,
            ["Имя секции", "alpha", "cost", "kind", "Zeta"],
        )
        rows = {
            model.data(model.index(row, 0)): [
                model.data(model.index(row, column))
                for column in range(model.columnCount())
            ]
            for row in range(model.rowCount())
        }
        self.assertEqual(
            rows["food_b"],
            ["food_b", "a", "20", "i_food", ""],
        )
        self.assertEqual(
            rows["gun_a"],
            ["gun_a", "gun_alpha", "1000", "w_rifle", ""],
        )
        all_values = [
            str(value)
            for values in rows.values()
            for value in values
        ]
        self.assertNotIn("name_food_a", all_values)
        self.assertNotIn("desc_food_a", all_values)
        self.assertNotIn("short_a", all_values)

    def test_table_respects_search_and_kind_filters(self):
        self.window.table_view_btn.click()
        _app.processEvents()
        self.window.filter_edit.setText("gun_a")
        self.window._filter_timer.stop()
        self.window._apply_filter_now()
        _app.processEvents()
        self.assertEqual(self.window.table_model.rowCount(), 1)
        self.assertEqual(
            self.window.table_model.data(self.window.table_model.index(0, 0)),
            "gun_a",
        )

        self.window.filter_edit.clear()
        self.window._filter_timer.stop()
        self.window._apply_filter_now()
        self.window.kind_list.clearSelection()
        for row in range(self.window.kind_list.count()):
            kind_item = self.window.kind_list.item(row)
            if kind_item.data(Qt.UserRole) == "i_food":
                kind_item.setSelected(True)
        _app.processEvents()
        self.assertEqual(self.window.table_model.rowCount(), 2)
        headers = [
            self.window.table_model.headerData(column, Qt.Horizontal)
            for column in range(self.window.table_model.columnCount())
        ]
        self.assertIn("Zeta", headers)
        self.assertIn("alpha", headers)
        self.assertNotIn("inv_name_short", headers)

    def test_table_cell_edit_uses_field_edit_callback(self):
        calls = []
        window = ItemViewerWindow(
            can_edit=lambda: True,
            on_field_edit=lambda section, key, value: (
                calls.append((section, key, value)) or True
            ),
        )
        self.addCleanup(window.close)
        window.set_catalog(_catalog(), {})
        window.table_view_btn.click()
        _app.processEvents()
        model = window.table_model
        self.assertTrue(
            window.table_view.editTriggers()
            & QAbstractItemView.DoubleClicked
        )
        rows = {
            model.data(model.index(row, 0)): row
            for row in range(model.rowCount())
        }
        self.assertFalse(
            bool(
                model.flags(model.index(rows["food_a"], 0))
                & Qt.ItemIsEditable
            )
        )
        cost = model.index(rows["food_a"], model.column_index_of("cost"))
        self.assertTrue(bool(model.flags(cost) & Qt.ItemIsEditable))
        self.assertTrue(model.setData(cost, "42", Qt.EditRole))
        self.assertEqual(calls, [("food_a", "cost", "42")])
        # Модель не подменяет источник истины до обновления проекции.
        self.assertEqual(model.data(cost), "10")
        self.assertFalse(model.setData(cost, "10", Qt.EditRole))
        self.assertFalse(model.setData(cost, "4\n2", Qt.EditRole))
        self.assertEqual(len(calls), 1)

        # Пустая ячейка существующей колонки добавляет поле секции.
        zeta = model.index(
            rows["food_b"],
            model.column_index_of("Zeta"),
        )
        self.assertTrue(model.setData(zeta, "z2", Qt.EditRole))
        self.assertEqual(calls[-1], ("food_b", "Zeta", "z2"))

    def test_table_cell_is_readonly_without_callback_or_in_multi_select(self):
        window = ItemViewerWindow(can_edit=lambda: True)
        self.addCleanup(window.close)
        window.set_catalog(_catalog(), {})
        window.table_view_btn.click()
        _app.processEvents()
        model = window.table_model
        cost = model.index(0, model.column_index_of("cost"))
        self.assertFalse(bool(model.flags(cost) & Qt.ItemIsEditable))
        self.assertFalse(model.setData(cost, "42", Qt.EditRole))

        calls = []
        window2 = ItemViewerWindow(
            can_edit=lambda: True,
            on_field_edit=lambda section, key, value: (
                calls.append((section, key, value)) or True
            ),
        )
        self.addCleanup(window2.close)
        window2.set_catalog(_catalog(), {})
        window2.multi_edit_btn.click()
        _app.processEvents()
        model2 = window2.table_model
        cost2 = model2.index(0, model2.column_index_of("cost"))
        self.assertFalse(bool(model2.flags(cost2) & Qt.ItemIsEditable))
        self.assertFalse(model2.setData(cost2, "42", Qt.EditRole))
        self.assertEqual(calls, [])

    def test_update_section_notifies_table_about_field_changes(self):
        window = ItemViewerWindow(can_edit=lambda: True)
        self.addCleanup(window.close)
        window.set_catalog(_catalog(), {})
        window.table_view_btn.click()
        _app.processEvents()
        changed = []
        window.model.dataChanged.connect(lambda *args: changed.append(True))
        updated = _item(
            "food_a",
            "i_food",
            (
                ItemField("cost", "777"),
                ItemField("Zeta", "z"),
            ),
        )
        window.update_section("food_a", updated)
        _app.processEvents()
        self.assertTrue(changed)
        model = window.table_model
        row = next(
            row
            for row in range(model.rowCount())
            if model.data(model.index(row, 0)) == "food_a"
        )
        self.assertEqual(
            model.data(model.index(row, model.column_index_of("cost"))),
            "777",
        )

    def test_table_selection_updates_current_card_entry(self):
        self.window.table_view_btn.click()
        _app.processEvents()
        model = self.window.table_model
        row_index = next(
            row
            for row in range(model.rowCount())
            if model.data(model.index(row, 0)) == "gun_a"
        )
        self.window.table_view.setCurrentIndex(model.index(row_index, 0))
        _app.processEvents()
        self.assertEqual(
            self.window.card.entry().section,
            "gun_a",
        )

    def test_view_icons_draw(self):
        for mode in ("icons", "table"):
            icon = _view_mode_icon(mode, "#ffffff")
            self.assertFalse(icon.isNull())
            self.assertFalse(icon.pixmap(20, 20).isNull())

    def test_table_view_icon_is_list_style(self):
        icon = _view_mode_icon("table", "#ffffff")
        image = icon.pixmap(32, 32).toImage()
        if image.width() != 32 or image.height() != 32:
            image = image.scaled(32, 32)
        for center_y in (7, 16, 25):
            # Рамка слева и строка справа на одной высоте.
            self.assertGreater(image.pixelColor(4, center_y).alpha(), 0)
            self.assertGreater(image.pixelColor(20, center_y).alpha(), 0)
            # Внутри рамки и между строками пусто.
            self.assertEqual(image.pixelColor(7, center_y).alpha(), 0)
            self.assertEqual(
                image.pixelColor(20, center_y - 3).alpha(),
                0,
            )

    def test_window_defaults_to_maximized(self):
        window = ItemViewerWindow()
        self.addCleanup(window.close)
        flags = window.windowFlags()
        self.assertTrue(bool(flags & Qt.WindowMinimizeButtonHint))
        self.assertTrue(bool(flags & Qt.WindowMaximizeButtonHint))
        self.assertFalse(bool(flags & Qt.WindowContextHelpButtonHint))
        self.assertTrue(
            bool(window.windowState() & Qt.WindowMaximized)
        )
        window.show()
        _app.processEvents()
        self.assertTrue(window.isMaximized())

    def _headers(self):
        model = self.window.table_model
        return [
            model.headerData(column, Qt.Horizontal)
            for column in range(model.columnCount())
        ]

    def _enter_column_mode(self, column=0):
        self.window.table_view_btn.click()
        _app.processEvents()
        self.assertTrue(
            self.window._enter_column_order_mode(column)
        )

    def _controls(self, key):
        return self.window.column_order_panels[key]

    def test_long_press_header_activates_column_order_mode(self):
        self.window.show()
        _app.processEvents()
        self.window.table_view_btn.click()
        _app.processEvents()
        header = self.window.table_header
        header._long_press_timer.setInterval(10)
        x = (
            header.sectionViewportPosition(2)
            + header.sectionSize(2) // 2
        )
        y = header.viewport().height() // 2
        QTest.mousePress(
            header.viewport(),
            Qt.LeftButton,
            Qt.NoModifier,
            QPoint(x, y),
        )
        QTest.qWait(30)
        QTest.mouseRelease(
            header.viewport(),
            Qt.LeftButton,
            Qt.NoModifier,
            QPoint(x, y),
        )
        _app.processEvents()
        self.assertTrue(self.window._column_order_mode)
        self.assertFalse(self.window.column_order_strip.isHidden())
        self.assertTrue(self.window.column_order_panels)
        self.assertTrue(
            set(self.window.column_order_panels).issubset(
                {"alpha", "cost", "kind", "zeta"}
            )
        )
        self.assertNotIn("", self.window.column_order_panels)
        for controls in self.window.column_order_panels.values():
            self.assertFalse(controls["panel"].isHidden())
        self.assertEqual(
            self.window.close_btn.text(),
            "Завершить редактирование положения столбцов",
        )

    def test_right_click_header_has_column_order_mode_action(self):
        self.window.show()
        _app.processEvents()
        self.window.table_view_btn.click()
        _app.processEvents()

        def choose_first(menu, *_args, **_kwargs):
            for action in menu.actions():
                if action.text() == "Редактировать положение столбцов":
                    return action
            return None

        header = self.window.table_header
        x = (
            header.sectionViewportPosition(2)
            + header.sectionSize(2) // 2
        )
        y = header.viewport().height() // 2
        event = QContextMenuEvent(
            QContextMenuEvent.Mouse,
            QPoint(x, y),
            header.viewport().mapToGlobal(QPoint(x, y)),
        )
        with patch(
            "modules.item_browser.item_viewer.QMenu.exec_",
            new=choose_first,
        ):
            QApplication.sendEvent(header.viewport(), event)
        _app.processEvents()
        self.assertTrue(self.window._column_order_mode)
        self.assertTrue(self.window.column_order_panels)
        self.assertTrue(
            set(self.window.column_order_panels).issubset(
                {"alpha", "cost", "kind", "zeta"}
            )
        )

    def test_column_order_buttons_move_step_and_to_edge(self):
        self._enter_column_mode(2)
        model = self.window.table_model
        self.assertEqual(
            self._headers(),
            ["Имя секции", "alpha", "cost", "kind", "Zeta"],
        )
        cost = self._controls("cost")
        self.assertTrue(cost["left"].isEnabled())
        self.assertTrue(cost["right_edge"].isEnabled())

        cost["left"].click()
        self.assertEqual(
            self._headers(),
            ["Имя секции", "cost", "alpha", "kind", "Zeta"],
        )
        self.assertFalse(cost["left"].isEnabled())
        self.assertFalse(cost["left_edge"].isEnabled())

        cost["right_edge"].click()
        self.assertEqual(
            self._headers(),
            ["Имя секции", "alpha", "kind", "Zeta", "cost"],
        )
        self.assertFalse(model.can_move_column_right("cost"))
        self.assertTrue(model.can_move_column_left("cost"))
        # cost у границы видимой области: вернём его к началу и
        # продолжим проверять кнопки.
        self.assertTrue(model.move_column_to_left_edge("cost"))
        self.assertEqual(
            self._headers(),
            ["Имя секции", "cost", "alpha", "kind", "Zeta"],
        )
        cost = self._controls("cost")
        self.assertTrue(cost["right"].isEnabled())
        cost["right"].click()
        self.assertEqual(
            self._headers(),
            ["Имя секции", "alpha", "cost", "kind", "Zeta"],
        )
        self.assertEqual(
            model.column_index_of("cost"),
            2,
        )

    def test_pin_moves_to_pinned_block_and_unpin_to_unpinned_start(self):
        model = self.window.table_model
        self.window.table_view_btn.click()
        _app.processEvents()
        self.assertEqual(
            self._headers(),
            ["Имя секции", "alpha", "cost", "kind", "Zeta"],
        )
        self.assertTrue(model.set_pinned("cost", True))
        self.assertEqual(
            self._headers(),
            ["Имя секции", "cost", "alpha", "kind", "Zeta"],
        )
        self.assertEqual(model.column_index_of("cost"), 1)
        self.assertTrue(model.set_pinned("kind", True))
        self.assertEqual(
            self._headers(),
            ["Имя секции", "cost", "kind", "alpha", "Zeta"],
        )
        self.assertEqual(model.column_index_of("cost"), 1)
        self.assertEqual(model.column_index_of("kind"), 2)

        # Снятие закрепления ставит столбец первым среди незакреплённых.
        self.assertTrue(model.set_pinned("cost", False))
        self.assertEqual(
            self._headers(),
            ["Имя секции", "kind", "cost", "alpha", "Zeta"],
        )
        self.assertEqual(model.column_index_of("kind"), 1)
        self.assertEqual(model.column_index_of("cost"), 2)

    def test_moves_work_only_inside_pinned_or_unpinned_group(self):
        model = self.window.table_model
        self.window.table_view_btn.click()
        _app.processEvents()
        model.set_pinned("cost", True)
        model.set_pinned("kind", True)
        self.assertEqual(
            self._headers(),
            ["Имя секции", "cost", "kind", "alpha", "Zeta"],
        )
        self.assertTrue(model.can_move_column_right("cost"))
        self.assertFalse(model.can_move_column_left("cost"))
        self.assertTrue(model.move_column_right("cost"))
        self.assertEqual(
            self._headers(),
            ["Имя секции", "kind", "cost", "alpha", "Zeta"],
        )
        # Граница закреплённых и незакреплённых закрыта в обе стороны.
        self.assertFalse(model.can_move_column_right("cost"))
        self.assertFalse(model.move_column_to_right_edge("cost"))
        self.assertFalse(model.can_move_column_left("alpha"))
        self.assertFalse(model.move_column_to_left_edge("alpha"))
        # Внутри незакреплённых перемещение работает.
        self.assertTrue(model.can_move_column_right("alpha"))
        self.assertTrue(model.move_column_right("alpha"))
        self.assertEqual(
            self._headers(),
            ["Имя секции", "kind", "cost", "Zeta", "alpha"],
        )
        # Внутри закреплённых — тоже.
        self.assertTrue(model.can_move_column_right("kind"))
        self.assertTrue(model.move_column_right("kind"))
        self.assertEqual(
            self._headers(),
            ["Имя секции", "cost", "kind", "Zeta", "alpha"],
        )
        self.assertFalse(model.can_move_column_right("kind"))

    def test_pinned_index_stable_across_kind_and_empty_pinned_stays(self):
        window = ItemViewerWindow()
        self.addCleanup(window.close)
        window.set_catalog(
            ItemCatalog(
                items=(
                    ItemEntry(
                        section="food_x",
                        fields=(
                            ItemField("kind", "i_food"),
                            ItemField("alpha", "1"),
                            ItemField("cost", "10"),
                            ItemField("empty_a", ""),
                        ),
                    ),
                    ItemEntry(
                        section="gun_x",
                        fields=(
                            ItemField("kind", "w_rifle"),
                            ItemField("alpha", "2"),
                            ItemField("cost", "20"),
                            ItemField("gun_only", "7"),
                        ),
                    ),
                )
            ),
            {},
        )
        window.show()
        _app.processEvents()
        window.table_view_btn.click()
        _app.processEvents()
        model = window.table_model
        self.assertTrue(model.set_pinned("cost", True))
        self.assertTrue(model.set_pinned("gun_only", True))
        self.assertEqual(model.column_index_of("cost"), 1)
        self.assertEqual(model.column_index_of("gun_only"), 2)

        window.kind_list.clearSelection()
        for row in range(window.kind_list.count()):
            item = window.kind_list.item(row)
            if item.data(Qt.UserRole) == "i_food":
                item.setSelected(True)
        _app.processEvents()
        headers = [
            model.headerData(column, Qt.Horizontal)
            for column in range(model.columnCount())
        ]
        self.assertEqual(headers[:3], ["Имя секции", "cost", "gun_only"])
        self.assertEqual(model.column_index_of("cost"), 1)
        self.assertEqual(model.column_index_of("gun_only"), 2)
        # Закреплённый столбец, которого нет в kind, остаётся пустым.
        self.assertEqual(
            model.data(model.index(0, model.column_index_of("gun_only"))),
            "",
        )
        # Непустые/пустые незакреплённые идут после закреплённого блока;
        # новый pin встаёт на ближайший доступный левый индекс.
        self.assertTrue(model.set_pinned("empty_a", True))
        self.assertEqual(model.column_index_of("cost"), 1)
        self.assertEqual(model.column_index_of("gun_only"), 2)
        self.assertEqual(model.column_index_of("empty_a"), 3)
        self.assertTrue(model.is_empty_column("empty_a"))
        window.filter_edit.setText("food")
        window._filter_timer.stop()
        window._apply_filter_now()
        _app.processEvents()
        self.assertEqual(model.column_index_of("cost"), 1)
        self.assertEqual(model.column_index_of("gun_only"), 2)
        self.assertEqual(model.column_index_of("empty_a"), 3)

    def test_section_column_is_always_pinned_and_fixed(self):
        self._enter_column_mode(0)
        model = self.window.table_model
        self.assertTrue(model.is_pinned(""))
        self.assertNotIn("", self.window.column_order_panels)
        model.set_pinned("", False)
        self.assertTrue(model.is_pinned(""))
        self.assertFalse(model.move_column_to_right_edge(""))
        self.assertEqual(self._headers()[0], "Имя секции")

    def test_column_order_mode_controls_and_close_button(self):
        self._enter_column_mode(0)
        self.window.show()
        _app.processEvents()
        self.assertFalse(hasattr(self.window, "finish_column_order_btn"))
        self.assertTrue(self.window.column_order_panels)
        self.assertTrue(
            set(self.window.column_order_panels).issubset(
                {"alpha", "cost", "kind", "zeta"}
            )
        )
        for key, controls in self.window.column_order_panels.items():
            panel = controls["panel"]
            self.assertGreater(panel.width(), 0, key)
            self.assertGreater(panel.height(), 0, key)
        self.assertTrue(
            any(
                not controls["panel"].isHidden()
                for controls in self.window.column_order_panels.values()
            )
        )
        self.assertEqual(
            self.window.close_btn.text(),
            "Завершить редактирование положения столбцов",
        )
        self.assertNotIn("\n", self.window.close_btn.text())
        self.assertIn(
            "background-color:",
            self.window.close_btn.styleSheet(),
        )
        self.assertIn(
            self.window._palette("accent_red")
            or self.window.palette().color(QPalette.Highlight).name(),
            self.window.close_btn.styleSheet(),
        )
        self.window.close_btn.click()
        _app.processEvents()
        self.assertFalse(self.window._column_order_mode)
        self.assertEqual(self.window.column_order_panels, {})
        self.assertEqual(self.window.close_btn.text(), "Закрыть")
        self.assertEqual(self.window.close_btn.styleSheet(), "")

    def test_kind_change_repositions_column_order_panels(self):
        window = ItemViewerWindow()
        self.addCleanup(window.close)
        window.set_catalog(
            ItemCatalog(
                items=(
                    _item(
                        "food_x",
                        "i_food",
                        (
                            ItemField("food_a", "1"),
                            ItemField("food_b", "2"),
                            ItemField("food_c", "3"),
                        ),
                    ),
                    _item(
                        "gun_x",
                        "w_rifle",
                        (
                            ItemField("gun_a", "1"),
                            ItemField("gun_b", "2"),
                            ItemField("gun_c", "3"),
                            ItemField("gun_d", "4"),
                        ),
                    ),
                )
            ),
            {},
        )
        window.show()
        _app.processEvents()
        window.table_view_btn.click()
        _app.processEvents()
        self.assertTrue(window._enter_column_order_mode(0))
        _app.processEvents()

        window.kind_list.clearSelection()
        for row in range(window.kind_list.count()):
            kind_item = window.kind_list.item(row)
            if kind_item.data(Qt.UserRole) == "i_food":
                kind_item.setSelected(True)
        _app.processEvents()
        headers = [
            window.table_model.headerData(column, Qt.Horizontal)
            for column in range(window.table_model.columnCount())
        ]
        self.assertNotIn("gun_a", headers)
        self.assertIn("food_a", headers)
        expected_keys = {
            "food_a",
            "food_b",
            "food_c",
            "kind",
        }
        self.assertTrue(window.column_order_panels)
        self.assertTrue(
            set(window.column_order_panels).issubset(expected_keys)
        )
        header = window.table_header
        strip_width = window.column_order_strip.width()
        for key, controls in window.column_order_panels.items():
            index = window.table_model.column_index_of(key)
            self.assertGreaterEqual(index, 0)
            width = max(int(header.sectionSize(index)) - 2, 100)
            expected_x = int(header.sectionViewportPosition(index))
            max_x = max(0, strip_width - width)
            expected_x = max(0, min(expected_x, max_x))
            panel = controls["panel"]
            self.assertEqual(panel.x(), expected_x, key)
            self.assertEqual(panel.width(), width, key)

    def test_many_columns_create_panels_only_for_visible_columns(self):
        window = ItemViewerWindow()
        self.addCleanup(window.close)
        fields = [ItemField("kind", "i_food")]
        fields.extend(
            ItemField("field_%04d" % index, "1")
            for index in range(400)
        )
        window.set_catalog(
            ItemCatalog(
                items=(
                    ItemEntry(
                        section="many",
                        fields=tuple(fields),
                        name_text="Many",
                    ),
                )
            ),
            {},
        )
        window.show()
        _app.processEvents()
        window.table_view_btn.click()
        _app.processEvents()
        self.assertTrue(window._enter_column_order_mode(0))
        _app.processEvents()
        self.assertLess(len(window.column_order_panels), 40)
        self.assertNotIn("", window.column_order_panels)
        window._exit_column_order_mode()
        self.assertEqual(window.column_order_panels, {})

    def test_column_order_persists_across_filters(self):
        self._enter_column_mode(2)
        self._controls("cost")["left_edge"].click()
        self.assertEqual(
            self._headers(),
            ["Имя секции", "cost", "alpha", "kind", "Zeta"],
        )
        self.window._exit_column_order_mode()
        self.window.kind_list.clearSelection()
        for row in range(self.window.kind_list.count()):
            item = self.window.kind_list.item(row)
            if item.data(Qt.UserRole) == "i_food":
                item.setSelected(True)
        _app.processEvents()
        headers = self._headers()
        self.assertEqual(headers[0], "Имя секции")
        self.assertEqual(headers[1], "cost")
        self.assertNotIn("inv_name", headers)
        self.assertNotIn("inv_name_short", headers)
        self.assertNotIn("description", headers)

    def test_pin_icon_draws(self):
        icon = _pin_icon("#ffffff")
        self.assertFalse(icon.isNull())
        self.assertFalse(icon.pixmap(16, 16).isNull())

    def test_empty_unpinned_columns_move_to_end(self):
        window = ItemViewerWindow()
        self.addCleanup(window.close)
        window.set_catalog(
            ItemCatalog(
                items=(
                    ItemEntry(
                        section="a",
                        fields=(
                            ItemField("kind", "i_food"),
                            ItemField("alpha", "1"),
                            ItemField("empty_a", ""),
                            ItemField("empty_b", "   "),
                            ItemField("cost", "10"),
                            ItemField("zeta", "9"),
                        ),
                    ),
                    ItemEntry(
                        section="b",
                        fields=(
                            ItemField("kind", "i_food"),
                            ItemField("alpha", "2"),
                            ItemField("empty_a", ""),
                            ItemField("cost", "20"),
                            ItemField("zeta", "8"),
                        ),
                    ),
                )
            ),
            {},
        )
        window.table_view_btn.click()
        _app.processEvents()
        model = window.table_model
        headers = [
            model.headerData(column, Qt.Horizontal)
            for column in range(model.columnCount())
        ]
        self.assertEqual(
            headers,
            [
                "Имя секции",
                "alpha",
                "cost",
                "kind",
                "zeta",
                "empty_a",
                "empty_b",
            ],
        )
        self.assertTrue(model.is_empty_column("empty_a"))
        self.assertTrue(model.is_empty_column("empty_b"))
        self.assertFalse(model.is_empty_column("alpha"))

        # Пользователь может переставить любой столбец как хочет:
        # авто-порядок пустых — только стартовое условие.
        self.assertTrue(model.can_move_column_right("zeta"))
        self.assertTrue(model.move_column_right("zeta"))
        self.assertEqual(
            [
                model.headerData(column, Qt.Horizontal)
                for column in range(model.columnCount())
            ],
            [
                "Имя секции",
                "alpha",
                "cost",
                "kind",
                "empty_a",
                "zeta",
                "empty_b",
            ],
        )
        self.assertFalse(model.export_layout()["auto_empty"])
        # Ручной порядок не сбрасывается при пересчёте колонок.
        model._columns = None
        self.assertEqual(
            [
                model.headerData(column, Qt.Horizontal)
                for column in range(model.columnCount())
            ],
            [
                "Имя секции",
                "alpha",
                "cost",
                "kind",
                "empty_a",
                "zeta",
                "empty_b",
            ],
        )
        self.assertTrue(model.can_move_column_left("empty_b"))
        self.assertTrue(model.move_column_left("empty_b"))
        self.assertEqual(
            [
                model.headerData(column, Qt.Horizontal)
                for column in range(model.columnCount())
            ],
            [
                "Имя секции",
                "alpha",
                "cost",
                "kind",
                "empty_a",
                "empty_b",
                "zeta",
            ],
        )

        # При смене поиска/фильтра пустые снова уезжают в конец.
        window.filter_edit.setText("a")
        window._filter_timer.stop()
        window._apply_filter_now()
        _app.processEvents()
        self.assertEqual(
            [
                model.headerData(column, Qt.Horizontal)
                for column in range(model.columnCount())
            ],
            headers,
        )
        window.filter_edit.clear()
        window._filter_timer.stop()
        window._apply_filter_now()
        _app.processEvents()
        self.assertEqual(
            [
                model.headerData(column, Qt.Horizontal)
                for column in range(model.columnCount())
            ],
            headers,
        )

        # Закрепление поднимает пустой столбец в закреплённый блок;
        # там он остаётся пустым и не улетает при смене фильтра.
        self.assertTrue(model.set_pinned("empty_a", True))
        self.assertEqual(model.column_index_of("empty_a"), 1)
        self.assertTrue(model.is_empty_column("empty_a"))
        self.assertEqual(
            [
                model.headerData(column, Qt.Horizontal)
                for column in range(model.columnCount())
            ],
            [
                "Имя секции",
                "empty_a",
                "alpha",
                "cost",
                "kind",
                "zeta",
                "empty_b",
            ],
        )
        window.filter_edit.setText("a")
        window._filter_timer.stop()
        window._apply_filter_now()
        _app.processEvents()
        self.assertEqual(model.column_index_of("empty_a"), 1)
        self.assertEqual(model.column_index_of("empty_b"), 6)
        # Открепление перемещает в начало незакреплённой группы.
        model.set_pinned("empty_a", False)
        self.assertEqual(model.column_index_of("empty_a"), 1)
        self.assertEqual(model.column_index_of("empty_b"), 6)


if __name__ == "__main__":
    unittest.main()
