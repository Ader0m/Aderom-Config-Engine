# -*- coding: utf-8 -*-
"""Мультиредактирование полей предметов: EditSet, статусы, UI и пакет."""

import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401
from tests.item_domain_support import make_viewer_feature

from PyQt5.QtCore import QItemSelectionModel, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QAbstractItemView
from tests.qt_support import qapp
from sdk.features.documents import ResolvedFieldEdit
from sdk.features.items import ItemCatalog, ItemEntry, ItemField
from modules.item_browser.item_viewer import (
    MAX_SECTION_REFRESH,
    ItemViewerFeature,
    ItemViewerWindow,
)
from modules.item_browser.tasks import extract_sections_job
from modules.item_browser.multi_edit import (
    ItemMultiEditDialog,
    ItemMultiEditSet,
    MultiEditPending,
    build_batch_edits,
    build_field_statuses,
    summary_text,
)
from ui.bus import EventBus

_app = qapp()


def _item(section, kind, fields):
    values = [
        ItemField("kind", kind, 2),
        ItemField("inv_name", "name_%s" % section, 2),
        ItemField("description", "desc_%s" % section, 3),
        ItemField("inv_grid_x", "0", 0),
        ItemField("inv_grid_y", "0", 0),
        ItemField("inv_grid_width", "1", 0),
        ItemField("inv_grid_height", "1", 0),
    ]
    values.extend(fields)
    return ItemEntry(section=section, fields=tuple(values))


def _entries():
    return [
        _item(
            "food_a",
            "i_food",
            (
                ItemField("cost", "10", 4),
                ItemField("items", "a, b", 5),
            ),
        ),
        _item(
            "food_b",
            "i_food",
            (
                ItemField("cost", "20", 4),
                ItemField("items", "a", 5),
                ItemField("extra", "e", 6),
            ),
        ),
        _item(
            "gun_a",
            "w_rifle",
            (
                ItemField("cost", "100", 4),
                ItemField("ammo_class", "9x18", 5),
            ),
        ),
    ]


def _catalog():
    return ItemCatalog(items=tuple(_entries()))


class _Sub:
    def unsubscribe(self):
        pass


class _Events:
    def __init__(self):
        self.handlers = {}

    def subscribe(self, event, handler, priority=0):
        self.handlers[event] = handler
        return _Sub()

    def publish(self, event, payload=None):
        handler = self.handlers.get(event)
        if handler is not None:
            handler(payload)


class _Ui:
    def __init__(self):
        self.errors = []
        self.logs = []
        self.statuses = []
        self.windows = []
        self.active = True

    def is_project_active(self):
        return self.active

    def theme_color(self, name, fallback=None):
        return fallback or ""

    def show_error(self, message):
        self.errors.append(str(message))

    def log(self, message):
        self.logs.append(str(message))

    def set_status(self, message, timeout=0):
        self.statuses.append((str(message), timeout))

    def open_window(self, spec, window):
        self.windows.append((spec, window))
        return True

    def close_module_window(self, key):
        return True

    def project_overlay(self):
        return None

    def workspace_generation(self):
        return 0

    def register_action_handler(self, action, handler, priority=0):
        return _Sub()


class _Handle:
    def __init__(self):
        self.cancelled = 0

    def cancel(self):
        self.cancelled += 1


class _Documents:
    def __init__(self):
        self.calls = []
        self.handle = _Handle()
        self.auto_done = True
        self.done = None
        self.progress = None

    def has_resolved_document(self, tab_id):
        return True

    def resolved_document_title(self, tab_id):
        return "[Res]system.ltx"

    def apply_resolved_edits_async(
        self,
        tab_id,
        edits,
        *,
        on_done=None,
        on_progress=None,
    ):
        self.calls.append((tab_id, tuple(edits)))
        self.done = on_done
        self.progress = on_progress
        if on_progress is not None:
            on_progress(1, 1, "готово")
        if self.auto_done and on_done is not None:
            on_done(True, None)
        return self.handle


class _Tasks:
    def operation_active(self, key):
        return False

    def run(self, *args, **kwargs):
        return True

    def run_process(self, *args, **kwargs):
        return True

    def progress(self, *args, **kwargs):
        return True


class _Ctx:
    def __init__(self):
        self.ui = _Ui()
        self.events = _Events()
        self.documents = _Documents()
        self.items = None
        self.tasks = _Tasks()
        self.projects = SimpleNamespace()
        self.services = SimpleNamespace()
        self.paths = SimpleNamespace(
            key=lambda value: str(Path(value)).lower()
        )


class MultiEditSetTest(unittest.TestCase):
    def test_edit_set_lifecycle_and_kind_lock(self):
        edit_set = ItemMultiEditSet()
        self.assertTrue(edit_set.bind("p1", "tab1"))
        edit_set.lock_kinds({"i_food"})
        self.assertTrue(edit_set.allows_kind("i_food"))
        self.assertFalse(edit_set.allows_kind("w_rifle"))
        edit_set.add("Food_A")
        edit_set.add("food_a")
        self.assertEqual(edit_set.sections(), ("Food_A",))
        self.assertEqual(edit_set.count(), 1)
        self.assertEqual(edit_set.prune({"other"}), ("Food_A",))
        self.assertEqual(edit_set.count(), 0)
        edit_set.add("food_b")
        self.assertTrue(edit_set.bind("p2", "tab1"))
        self.assertEqual(edit_set.count(), 0)
        self.assertFalse(edit_set.kinds_locked)

    def test_field_statuses_common_mixed_missing_protected(self):
        statuses = {
            status.key: status
            for status in build_field_statuses(_entries()[:2])
        }
        self.assertNotIn("inv_name", statuses)
        self.assertNotIn("description", statuses)
        self.assertEqual(statuses["cost"].status, "mixed")
        self.assertEqual(statuses["cost"].present_count, 2)
        self.assertEqual(statuses["extra"].status, "missing")
        self.assertEqual(statuses["extra"].missing_count, 1)
        self.assertEqual(statuses["kind"].status, "common")
        self.assertTrue(statuses["kind"].is_protected)
        self.assertTrue(statuses["items"].is_list)
        self.assertEqual(
            summary_text(2, 5),
            "2 полей × 5 предметов",
        )

    def test_build_batch_edits_operations_and_protected_guard(self):
        entries = _entries()[:2]
        edits = build_batch_edits(
            entries,
            (
                MultiEditPending("cost", "set", "77"),
                MultiEditPending("extra", "add_missing", "new"),
                MultiEditPending("items", "list_add", "c"),
                MultiEditPending("items", "list_remove", "a"),
            ),
        )
        # Последняя операция для того же поля перекрывает предыдущую.
        self.assertEqual(
            edits,
            (
                ResolvedFieldEdit("food_a", "cost", "set", "77"),
                ResolvedFieldEdit("food_b", "cost", "set", "77"),
                ResolvedFieldEdit("food_a", "extra", "set", "new"),
                ResolvedFieldEdit("food_a", "items", "set", "b"),
                ResolvedFieldEdit("food_b", "items", "delete", ""),
            ),
        )
        with self.assertRaises(ValueError):
            build_batch_edits(
                entries,
                (MultiEditPending("kind", "set", "i_med"),),
            )
        with self.assertRaises(ValueError):
            build_batch_edits(
                entries,
                (MultiEditPending("inv_name", "delete"),),
            )
        delete_edits = build_batch_edits(
            entries,
            (MultiEditPending("cost", "delete"),),
        )
        self.assertEqual(
            delete_edits,
            (
                ResolvedFieldEdit("food_a", "cost", "delete", ""),
                ResolvedFieldEdit("food_b", "cost", "delete", ""),
            ),
        )
        bare = [
            ItemEntry(
                section="x",
                fields=(ItemField("kind", "i_food"), ItemField("cost", "1")),
            ),
            ItemEntry(
                section="y",
                fields=(ItemField("kind", "i_food"), ItemField("cost", "2")),
            ),
        ]
        self.assertEqual(
            build_batch_edits(
                bare,
                (MultiEditPending("cost", "delete"),),
            ),
            (
                ResolvedFieldEdit("x", "cost", "delete", ""),
                ResolvedFieldEdit("y", "cost", "delete", ""),
            ),
        )


class MultiEditDialogTest(unittest.TestCase):
    def setUp(self):
        self.applied = []
        self.errors = []
        self.dialog = ItemMultiEditDialog(
            entries=_entries()[:2],
            on_apply=lambda edits: (
                self.applied.append(tuple(edits)) or True
            ),
            on_cancel_apply=lambda: self.errors.append("cancel"),
        )
        self.addCleanup(self.dialog.close)

    def _row_for(self, key):
        for row in range(self.dialog.fields_table.rowCount()):
            item = self.dialog.fields_table.item(row, 0)
            if item is not None and item.text().lower() == key.lower():
                return row
        self.fail("Поле %s не найдено в таблице" % key)

    def test_fields_table_statuses_and_protected_readonly(self):
        headers = [
            self.dialog.fields_table.horizontalHeaderItem(column).text()
            for column in range(self.dialog.fields_table.columnCount())
        ]
        self.assertEqual(
            headers,
            ["Поле", "Статус", "Значения", "Правка"],
        )
        cost_row = self._row_for("cost")
        self.assertEqual(
            self.dialog.fields_table.item(cost_row, 1).text(),
            "разные значения",
        )
        extra_row = self._row_for("extra")
        self.assertEqual(
            self.dialog.fields_table.item(extra_row, 1).text(),
            "отсутствует у части",
        )
        kind_row = self._row_for("kind")
        self.dialog._select_field_row(kind_row)
        self.dialog._on_field_selected()
        self.assertFalse(self.dialog.replace_btn.isEnabled())
        self.assertFalse(self.dialog.add_missing_btn.isEnabled())
        self.assertFalse(self.dialog.delete_btn.isEnabled())
        self.assertFalse(self.dialog.value_edit.isEnabled())
        self.assertNotIn("inv_name", self.dialog._status_by_key)

    def test_clicking_row_updates_control_panel(self):
        cost_row = self._row_for("cost")
        self.dialog.fields_table.selectRow(cost_row)
        _app.processEvents()
        self.assertEqual(self.dialog._current_key, "cost")
        self.assertIn(
            "cost",
            self.dialog.selected_field_label.text(),
        )
        self.assertTrue(self.dialog.replace_btn.isEnabled())

        kind_row = self._row_for("kind")
        self.dialog.fields_table.selectRow(kind_row)
        _app.processEvents()
        self.assertEqual(self.dialog._current_key, "kind")
        self.assertIn(
            "только просмотр",
            self.dialog.selected_field_label.text(),
        )
        self.assertFalse(self.dialog.replace_btn.isEnabled())
        self.assertFalse(self.dialog.value_edit.isEnabled())

    def test_filter_and_accumulate_apply_summary(self):
        self.dialog.field_filter_edit.setText("extra")
        rows_visible = [
            not self.dialog.fields_table.isRowHidden(row)
            for row in range(self.dialog.fields_table.rowCount())
        ]
        self.assertEqual(sum(rows_visible), 1)
        self.dialog.field_filter_edit.setText("")

        self.dialog._select_field_row(self._row_for("cost"))
        self.dialog._on_field_selected()
        self.dialog.value_edit.setText("77")
        self.dialog._stage_replace()
        self.assertEqual(
            self.dialog.pending_label.text(),
            "Накоплено: 1 полей × 2 предметов",
        )
        self.assertTrue(self.dialog.apply_btn.isEnabled())
        self.assertEqual(
            self.dialog.fields_table.item(
                self._row_for("cost"), 3
            ).text(),
            "Заменить → 77",
        )

        self.dialog._select_field_row(self._row_for("extra"))
        self.dialog._on_field_selected()
        self.dialog.value_edit.setText("new")
        self.dialog._stage_add_missing()
        self.assertEqual(
            self.dialog.pending_label.text(),
            "Накоплено: 2 полей × 2 предметов",
        )
        self.dialog._apply_clicked()
        self.assertEqual(len(self.applied), 1)
        edits = self.applied[0]
        self.assertIn(
            ResolvedFieldEdit("food_a", "cost", "set", "77"),
            edits,
        )
        self.assertIn(
            ResolvedFieldEdit("food_b", "cost", "set", "77"),
            edits,
        )
        self.assertIn(
            ResolvedFieldEdit("food_a", "extra", "set", "new"),
            edits,
        )

    def test_list_operations_and_progress_cancel(self):
        self.dialog._select_field_row(self._row_for("items"))
        self.dialog._on_field_selected()
        self.assertTrue(self.dialog.list_add_btn.isEnabled())
        self.dialog.list_value_edit.setText("c")
        self.dialog._stage_list_add()
        edits = self.dialog.build_edits()
        self.assertIn(
            ResolvedFieldEdit("food_a", "items", "set", "a, b, c"),
            edits,
        )
        self.assertIn(
            ResolvedFieldEdit("food_b", "items", "set", "a, c"),
            edits,
        )

        self.dialog.set_busy(True, "Работа")
        self.dialog.set_progress(1, 2, "Шаг")
        self.assertEqual(self.dialog.progress_bar.maximum(), 2)
        self.assertEqual(self.dialog.progress_bar.value(), 1)
        self.dialog.cancel_apply()
        self.assertEqual(self.errors, ["cancel"])
        self.dialog.finish_apply(False, "ошибка")
        self.assertFalse(self.dialog._busy)
        self.assertEqual(self.dialog.error_label.text(), "ошибка")


class WindowSelectionModeTest(unittest.TestCase):
    def setUp(self):
        self.sections = []
        self.enter_calls = []
        self.exit_calls = []
        self.start_calls = []

        def enter(kinds):
            self.enter_calls.append(kinds)
            return True

        self.window = ItemViewerWindow(
            get_edit_sections=lambda: tuple(self.sections),
            set_edit_sections=self._set_sections,
            on_selection_mode_enter=enter,
            on_selection_mode_exit=lambda: self.exit_calls.append(True),
            on_start_multi_edit=lambda: self.start_calls.append(True),
        )
        self.addCleanup(self.window.close)
        self.window.set_catalog(_catalog(), {})

    def _set_sections(self, values):
        self.sections = list(values)

    def _enter(self):
        self.window.multi_edit_btn.click()
        _app.processEvents()
        self.assertTrue(self.window._multi_select_mode)

    def test_mode_starts_table_but_keeps_window_active(self):
        self._enter()
        self.assertEqual(self.window._view_mode, "table")
        self.assertIs(
            self.window.view_stack.currentWidget(),
            self.window.table_page,
        )
        self.assertTrue(self.window.table_model.multi_select_mode())
        self.assertTrue(self.window.kind_list.isEnabled())
        self.assertTrue(self.window.icons_view_btn.isEnabled())
        self.assertTrue(self.window.kind_select_all_btn.isEnabled())
        self.assertFalse(self.window.multi_selection_bar.isHidden())
        self.assertEqual(
            self.window.multi_edit_btn.text(),
            "Завершить выбор",
        )
        self.assertEqual(len(self.enter_calls), 1)
        self.window._show_icons_view()
        self.assertEqual(self.window._view_mode, "icons")
        self.window._show_table_view()
        self.assertEqual(self.window._view_mode, "table")

        self.window.multi_edit_btn.click()
        _app.processEvents()
        self.assertFalse(self.window._multi_select_mode)
        self.assertEqual(self.exit_calls, [True])

    def test_checkboxes_ctrl_selection_visible_and_clear(self):
        self._enter()
        model = self.window.table_model
        index = model.index(0, 0)
        first_section = model.data(index, Qt.DisplayRole)
        self.assertEqual(model.data(index, Qt.CheckStateRole), Qt.Unchecked)
        model.setData(index, Qt.Checked, Qt.CheckStateRole)
        _app.processEvents()
        self.assertIn(first_section, self.sections)
        self.assertEqual(model.data(index, Qt.CheckStateRole), Qt.Checked)

        self.window._clear_selected_rows()
        self.assertEqual(self.sections, [])
        self.assertEqual(
            self.window.table_view.selectionMode(),
            QAbstractItemView.MultiSelection,
        )
        selection = self.window.table_view.selectionModel()
        flags = QItemSelectionModel.Select | QItemSelectionModel.Rows
        selection.select(model.index(0, 0), flags)
        selection.select(model.index(1, 0), flags)
        _app.processEvents()
        self.assertEqual(len(self.sections), 2)
        # Клик без Ctrl/Shift по выбранной строке снимает только её.
        selection.select(
            model.index(0, 0),
            QItemSelectionModel.Deselect | QItemSelectionModel.Rows,
        )
        _app.processEvents()
        self.assertEqual(len(self.sections), 1)
        self.assertNotIn(
            model.data(model.index(0, 0), Qt.DisplayRole),
            self.sections,
        )
        selection.select(
            model.index(0, 0),
            QItemSelectionModel.Select | QItemSelectionModel.Rows,
        )
        _app.processEvents()
        self.assertEqual(len(self.sections), 2)

        self.window.filter_edit.setText("food_a")
        self.window._apply_filter_now()
        self.window._select_visible_rows()
        self.assertEqual(len(self.sections), 2)
        # Смена kind не очищает уже выбранные предметы.
        self.window.kind_list.blockSignals(True)
        for index in range(self.window.kind_list.count()):
            item = self.window.kind_list.item(index)
            item.setSelected(
                str(item.data(Qt.UserRole) or "") == "w_rifle"
            )
        self.window.kind_list.blockSignals(False)
        self.window._on_kind_selection_changed()
        self.assertEqual(len(self.sections), 2)

        self.window.filter_edit.setText("")
        self.window._apply_filter_now()
        self.window._clear_selected_rows()
        self.assertEqual(self.sections, [])
        self.assertEqual(
            self.window.start_multi_edit_btn.text(),
            "Начать мультиредактирование (0)",
        )
        self.assertFalse(self.window.start_multi_edit_btn.isEnabled())
        self.window.table_model.setData(
            model.index(0, 0),
            Qt.Checked,
            Qt.CheckStateRole,
        )
        _app.processEvents()
        self.assertTrue(self.window.start_multi_edit_btn.isEnabled())
        self.window._start_multi_edit()
        self.assertEqual(self.start_calls, [True])

    def test_mouse_clicks_toggle_rows_without_ctrl_or_shift(self):
        self._enter()
        self.window.show()
        _app.processEvents()
        view = self.window.table_view
        model = self.window.table_model
        second = model.index(1, 1)
        QTest.mouseClick(
            view.viewport(),
            Qt.LeftButton,
            Qt.NoModifier,
            view.visualRect(second).center(),
        )
        _app.processEvents()
        self.assertEqual(len(self.sections), 1)
        first = model.index(0, 1)
        QTest.mouseClick(
            view.viewport(),
            Qt.LeftButton,
            Qt.NoModifier,
            view.visualRect(first).center(),
        )
        _app.processEvents()
        self.assertEqual(len(self.sections), 2)
        QTest.mouseClick(
            view.viewport(),
            Qt.LeftButton,
            Qt.NoModifier,
            view.visualRect(second).center(),
        )
        _app.processEvents()
        self.assertEqual(len(self.sections), 1)
        self.assertIn(
            model.data(model.index(0, 0), Qt.DisplayRole),
            self.sections,
        )

    def test_table_updates_after_entry_change_preserves_checkbox(self):
        self._enter()
        model = self.window.table_model
        index = model.index(0, 0)
        section = model.data(index, Qt.DisplayRole)
        model.setData(index, Qt.Checked, Qt.CheckStateRole)
        _app.processEvents()
        self.assertIn(section, self.sections)
        updated = _item(
            section,
            "i_food",
            (ItemField("cost", "777", 4),),
        )
        self.window.update_section(section, updated)
        _app.processEvents()
        index = model.index(0, 0)
        self.assertEqual(
            model.data(index, Qt.CheckStateRole),
            Qt.Checked,
        )
        headers = [
            model.column_label(model.column_key_at(column))
            for column in range(model.columnCount())
        ]
        self.assertIn("cost", headers)
        column = model.column_index_of("cost")
        self.assertEqual(
            model.data(model.index(0, column), Qt.DisplayRole),
            "777",
        )


class StandaloneWindowSelectionTest(unittest.TestCase):
    def test_window_without_feature_keeps_checkbox_selection(self):
        window = ItemViewerWindow()
        self.addCleanup(window.close)
        window.set_catalog(_catalog(), {})
        window.multi_edit_btn.click()
        _app.processEvents()
        self.assertTrue(window._multi_select_mode)
        model = window.table_model
        index = model.index(0, 0)
        self.assertEqual(model.data(index, Qt.CheckStateRole), Qt.Unchecked)
        model.setData(index, Qt.Checked, Qt.CheckStateRole)
        _app.processEvents()
        self.assertEqual(model.data(index, Qt.CheckStateRole), Qt.Checked)
        window._select_visible_rows()
        self.assertTrue(
            window.start_multi_edit_btn.text().endswith(
                "(%d)" % window.proxy.rowCount()
            )
        )
        window._clear_selected_rows()
        self.assertEqual(
            window.start_multi_edit_btn.text(),
            "Начать мультиредактирование (0)",
        )


class FeatureMultiEditIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.ctx = _Ctx()
        self.feature = make_viewer_feature(self.ctx, session=None)
        self.addCleanup(self.feature.close)
        self.feature._project_id = "p1"
        self.feature._tab_id = "base.resolved:system.ltx"
        self.feature._root_path = Path("system.ltx")
        self.feature._install_catalog_index(_catalog())
        self.window = ItemViewerWindow(
            get_edit_sections=self.feature._selected_edit_sections,
            set_edit_sections=self.feature._set_selected_edit_sections,
            on_selection_mode_enter=(
                self.feature._enter_multi_selection_mode
            ),
            on_selection_mode_exit=(
                self.feature._exit_multi_selection_mode
            ),
            on_selection_mode_kinds_changed=(
                self.feature._update_multi_selection_kinds
            ),
            on_start_multi_edit=self.feature._open_multi_edit_dialog,
        )
        self.addCleanup(self.window.close)
        self.feature._window = self.window
        self.window.set_catalog(_catalog(), {})

    def test_kind_lock_and_edit_set_binding(self):
        self.window.kind_list.blockSignals(True)
        for index in range(self.window.kind_list.count()):
            item = self.window.kind_list.item(index)
            item.setSelected(
                str(item.data(Qt.UserRole) or "") == "i_food"
            )
        self.window.kind_list.blockSignals(False)
        self.assertTrue(self.window.enter_multi_select_mode())
        self.assertTrue(self.feature._edit_set.kinds_locked)
        self.assertTrue(self.feature._edit_set.allows_kind("i_food"))
        self.assertFalse(self.feature._edit_set.allows_kind("w_rifle"))

        self.feature._set_selected_edit_sections(("food_a", "food_b"))
        self.assertEqual(
            self.feature._edit_set.sections(),
            ("food_a", "food_b"),
        )
        self.window.refresh_multi_selection_ui()
        self.assertIn("food_a", self.window._selected_entry_sections())
        # Смена kind не очищает выбор и расширяет допустимый набор.
        self.window.kind_list.blockSignals(True)
        for index in range(self.window.kind_list.count()):
            item = self.window.kind_list.item(index)
            item.setSelected(
                str(item.data(Qt.UserRole) or "") == "w_rifle"
            )
        self.window.kind_list.blockSignals(False)
        self.window._on_kind_selection_changed()
        self.assertEqual(
            self.feature._edit_set.sections(),
            ("food_a", "food_b"),
        )
        self.assertTrue(self.feature._edit_set.allows_kind("w_rifle"))
        self.assertTrue(self.feature._edit_set.allows_kind("i_food"))
        self.feature._set_selected_edit_sections(
            ("food_a", "food_b", "gun_a")
        )
        self.assertEqual(
            self.feature._edit_set.sections(),
            ("food_a", "food_b", "gun_a"),
        )

    def test_dialog_apply_runs_one_batch_and_schedules_refresh(self):
        self.assertTrue(self.feature._enter_multi_selection_mode(None))
        self.feature._set_selected_edit_sections(("food_a", "food_b"))
        self.assertTrue(self.feature._open_multi_edit_dialog())
        self.assertEqual(len(self.ctx.ui.windows), 1)
        dialog = self.ctx.ui.windows[0][1]
        self.assertIsInstance(dialog, ItemMultiEditDialog)
        row = None
        for index in range(dialog.fields_table.rowCount()):
            item = dialog.fields_table.item(index, 0)
            if item is not None and item.text() == "cost":
                row = index
                break
        self.assertIsNotNone(row)
        dialog._select_field_row(row)
        dialog._on_field_selected()
        dialog.value_edit.setText("55")
        dialog._stage_replace()
        dialog._apply_clicked()

        self.assertEqual(len(self.ctx.documents.calls), 1)
        tab_id, edits = self.ctx.documents.calls[0]
        self.assertEqual(tab_id, "base.resolved:system.ltx")
        self.assertEqual(
            edits,
            (
                ResolvedFieldEdit("food_a", "cost", "set", "55"),
                ResolvedFieldEdit("food_b", "cost", "set", "55"),
            ),
        )
        self.assertEqual(
            self.feature._multi_edit_handle,
            None,
        )
        self.assertIsNone(self.feature._multi_edit_dialog)
        self.assertEqual(
            self.feature._pending_sections,
            {"food_a", "food_b"},
        )
        self.assertTrue(
            any("мультиредактирование применено" in item.lower()
                for item in self.ctx.ui.logs)
        )

    def test_huge_saved_scope_marks_catalog_stale_instead_of_thousands(self):
        self.feature._pending_sections.clear()
        self.feature._catalog_stale = False
        saved = SimpleNamespace(
            kind="resolved",
            key=self.feature._tab_id,
            full=False,
            sections=tuple(
                "section_%d" % index
                for index in range(MAX_SECTION_REFRESH + 10)
            ),
        )
        self.feature._apply_saved_scope((saved,))
        self.assertTrue(self.feature._catalog_stale)
        self.assertEqual(self.feature._pending_sections, set())

    def test_extract_sections_job_finds_multiple_blocks(self):
        blocks = extract_sections_job(
            (
                "[a]\nx = 1\n[b]\ny = 2\n",
                ("a", "b", "missing"),
            )
        )
        self.assertEqual(
            [(section, offset) for section, _text, offset in blocks],
            [("a", 0), ("b", 2)],
        )

    def test_batch_error_is_shown_in_dialog_and_not_applied(self):
        self.ctx.documents.auto_done = False
        self.assertTrue(self.feature._enter_multi_selection_mode(None))
        self.feature._set_selected_edit_sections(("food_a",))
        self.assertTrue(self.feature._open_multi_edit_dialog())
        dialog = self.ctx.ui.windows[0][1]
        row = next(
            index
            for index in range(dialog.fields_table.rowCount())
            if dialog.fields_table.item(index, 0).text() == "cost"
        )
        dialog._select_field_row(row)
        dialog._on_field_selected()
        dialog.value_edit.setText("55")
        dialog._stage_replace()
        dialog._apply_clicked()
        self.assertIsNotNone(self.feature._multi_edit_handle)
        self.assertTrue(dialog._busy)
        self.ctx.documents.done(False, "ошибка теста")
        self.assertFalse(dialog._busy)
        self.assertIn("ошибка теста", dialog.error_label.text())
        self.assertEqual(self.feature._pending_sections, set())


if __name__ == "__main__":
    unittest.main()
