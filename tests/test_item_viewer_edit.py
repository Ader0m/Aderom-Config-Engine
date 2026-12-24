# -*- coding: utf-8 -*-
"""Правка resolved-строк из карточки предмета."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401
from tests.item_domain_support import make_viewer_feature

from PyQt5.QtCore import QPoint
from PyQt5.QtWidgets import QMenu

from tests.qt_support import qapp
from sdk.features.documents import (
    ResolvedFieldEdit,
    ResolvedSection,
    ResolvedSectionValue,
)
from sdk.features.items import ItemCatalog, ItemEntry, ItemField
from ui.bus import EventBus
from app.documents import (
    BatchFieldEditIntent,
    ResolvedDocumentSession,
    prepare_impact_batch_target,
    prepared_field_batch_from_target,
)
from modules.item_browser import item_viewer as item_viewer_module
from modules.item_browser.item_viewer import (
    ItemCardView,
    ItemViewerFeature,
    ItemViewerWindow,
)

_app = qapp()


def _item_sections(kind="i_food", cost="10"):
    return (
        ResolvedSection(
            "item",
            (),
            (
                ResolvedSectionValue(
                    "kind", kind, "item", "", ("item",)
                ),
                ResolvedSectionValue(
                    "cost", cost, "item", "", ("item",)
                ),
            ),
        ),
    )


class _Ui:
    def __init__(self):
        self.errors = []

    def is_project_active(self):
        return True

    def save_project_now(self):
        return 1

    def show_error(self, message):
        self.errors.append(str(message))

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


class _Documents:
    def __init__(self):
        self.document = None
        self.calls = []
        self.field_calls = []
        self.rename_calls = []
        self.batch_calls = []

    def _apply_impact(self, tab_id, edits):
        if self.document is None or tab_id != self.document.tab_id:
            return False
        target = prepare_impact_batch_target(
            self.document.current_text,
            self.document.provenance_sections(),
            edits,
        )
        prepared = prepared_field_batch_from_target(
            target,
            self.document.current_text,
            self.document.line_sources,
        )
        return self.document.apply(BatchFieldEditIntent(prepared))

    def resolved_draft(self, tab_id):
        if self.document is None or tab_id != self.document.tab_id:
            return None
        return self.document.snapshot()

    def apply_resolved_field_edit_async(
        self,
        tab_id,
        section,
        key,
        value,
        on_done=None,
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        self.field_calls.append((tab_id, section, key, value))
        ok = self._apply_impact(
            tab_id,
            (
                (
                    str(section),
                    str(key),
                    "set",
                    str(value),
                    inheritance_mode,
                    str(blocking_value or ""),
                ),
            ),
        )
        if on_done is not None:
            on_done(bool(ok), None if ok else "edit failed")
        return True

    def rename_resolved_field_async(
        self,
        tab_id,
        section,
        old_key,
        new_key,
        value,
        on_done=None,
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        self.rename_calls.append((tab_id, section, old_key, new_key, value))
        ok = self._apply_impact(
            tab_id,
            (
                (
                    str(section),
                    str(old_key),
                    "delete",
                    "",
                    inheritance_mode,
                    "",
                ),
                (
                    str(section),
                    str(new_key),
                    "set",
                    str(value),
                    inheritance_mode,
                    str(blocking_value or ""),
                ),
            ),
        )
        if on_done is not None:
            on_done(bool(ok), None if ok else "edit failed")
        return True

    def apply_resolved_edits_async(
        self,
        tab_id,
        edits,
        *,
        on_done=None,
        on_progress=None,
        owner=None,
    ):
        edits = tuple(edits)
        self.batch_calls.append((tab_id, edits))
        normalized = tuple(
            (
                str(edit.section),
                str(edit.key),
                str(edit.action),
                str(edit.value),
                getattr(edit, "inheritance_mode", None),
                str(getattr(edit, "blocking_value", "") or ""),
            )
            for edit in edits
        )
        ok = self._apply_impact(tab_id, normalized)
        if on_done is not None:
            on_done(bool(ok), None if ok else "edit failed")
        return object()

    def has_resolved_document(self, tab_id):
        return self.document is not None and tab_id == self.document.tab_id

    def resolved_document_title(self, tab_id):
        return ""

    def sync_resolved_tab(self, *args):
        pass

    def open_resolved_tab(self, *args, **kwargs):
        return True

    def open_resolved_document(self, *args, **kwargs):
        return True

    def update_resolved_draft(self, *args, **kwargs):
        return True

    def retain_resolved_document(self, tab_id):
        return True

    def release_resolved_document(self, tab_id):
        return True

    def undo_resolved_document(self, tab_id):
        return False

    def redo_resolved_document(self, tab_id):
        return False


class _Items:
    def item_entry(self, tab_id, section):
        return None


class _Tasks:
    def run(self, work, on_done=None, on_log=None, **kwargs):
        try:
            result = work(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return None

    def operation_active(self, operation_key):
        return False


class _Ctx:
    def __init__(self):
        self.ui = _Ui()
        self.events = EventBus()
        self.services = None
        self.documents = _Documents()
        self.items = _Items()
        self.projects = self.ui
        self.tasks = _Tasks()
        self.paths = SimpleNamespace(
            key=lambda value: str(Path(value)).lower(),
        )


class _Session:
    config_dir = None
    forest = None


class ItemLineEditTest(unittest.TestCase):
    def setUp(self):
        self.ctx = _Ctx()
        self.document = ResolvedDocumentSession(
            "base.resolved:system.ltx",
            Path("system.ltx"),
            "[Res]system.ltx",
            "[item]\nkind = i_food\ncost = 10\n",
            line_sources=(None, None, None),
            sections=_item_sections(),
        )
        self.ctx.documents.document = self.document
        self.feature = make_viewer_feature(self.ctx, _Session())
        self.feature._root_path = Path("system.ltx")
        self.feature._tab_id = self.document.tab_id
        self.feature._title = "[Res]system.ltx"

    def test_field_edit_uses_semantic_async_entry(self):
        self.assertTrue(
            self.feature._apply_field(
                self.document.tab_id,
                "item",
                "kind",
                "i_med",
            )
        )
        self.assertIn("kind = i_med", self.document.current_text)
        self.assertEqual(
            self.ctx.documents.field_calls,
            [(self.document.tab_id, "item", "kind", "i_med")],
        )

    def test_rename_field_uses_semantic_async_entry(self):
        self.assertTrue(
            self.feature._rename_field(
                self.document.tab_id,
                "item",
                "kind",
                "item_kind",
                "i_med",
            )
        )
        self.assertIn("item_kind = i_med", self.document.current_text)
        self.assertEqual(
            self.ctx.documents.rename_calls,
            [
                (
                    self.document.tab_id,
                    "item",
                    "kind",
                    "item_kind",
                    "i_med",
                ),
            ],
        )

    def test_delete_field_uses_batch_resolved_edits_async(self):
        self.assertTrue(
            self.feature._delete_field(
                self.document.tab_id,
                "item",
                "cost",
            )
        )
        self.assertNotIn("cost = 10", self.document.current_text)
        self.assertEqual(
            self.ctx.documents.batch_calls,
            [
                (
                    self.document.tab_id,
                    (
                        ResolvedFieldEdit(
                            "item",
                            "cost",
                            "delete",
                            "",
                        ),
                    ),
                ),
            ],
        )

    def test_old_line_edit_entry_points_are_removed(self):
        for name in (
            "_start_line_edit",
            "_replace_line",
            "_delete_line",
            "_insert_line",
            "_new_file_for_line",
        ):
            self.assertFalse(hasattr(self.feature, name), name)


class ItemCardViewTest(unittest.TestCase):
    def test_field_edit_uses_callback_and_refreshes(self):
        entry = ItemEntry(
            section="item",
            fields=(
                ItemField("kind", "i_food", 2),
                ItemField("cost", "10", 3),
            ),
        )
        calls = []

        def edit_field(section, key, value):
            calls.append((section, key, value))
            return True

        card = ItemCardView(
            get_entry=lambda: entry,
            get_image=lambda section: None,
            can_edit=lambda: True,
            on_field_edit=edit_field,
        )
        card.refresh()

        self.assertEqual(card.fields_table.rowCount(), 2)
        card.fields_table.item(0, 1).setText("i_med")

        self.assertEqual(calls, [("item", "kind", "i_med")])

    def test_add_field_parses_sdk_line_and_uses_field_edit(self):
        entry = ItemEntry(
            section="item",
            fields=(ItemField("kind", "i_food", 2),),
        )
        calls = []

        def edit_field(section, key, value):
            calls.append((section, key, value))
            return True

        card = ItemCardView(
            get_entry=lambda: entry,
            get_image=lambda section: None,
            can_edit=lambda: True,
            on_field_edit=edit_field,
        )
        card.refresh()
        with patch.object(
            item_viewer_module.QInputDialog,
            "getText",
            return_value=("new_key = 5", True),
        ):
            card._add_field(entry, entry.fields[0])
        self.assertEqual(calls, [("item", "new_key", "5")])

    def test_add_field_rejects_invalid_line(self):
        entry = ItemEntry(
            section="item",
            fields=(ItemField("kind", "i_food", 2),),
        )
        calls = []
        warnings = []
        card = ItemCardView(
            get_entry=lambda: entry,
            get_image=lambda section: None,
            can_edit=lambda: True,
            on_field_edit=lambda *args: calls.append(args) or True,
        )
        card.refresh()
        with patch.object(
            item_viewer_module.QInputDialog,
            "getText",
            return_value=("not a field", True),
        ), patch.object(
            item_viewer_module.QMessageBox,
            "warning",
            side_effect=lambda *args, **kwargs: warnings.append(args),
        ):
            card._add_field(entry, entry.fields[0])
        self.assertEqual(calls, [])
        self.assertTrue(warnings)

    def test_delete_selected_line_uses_field_delete_callback(self):
        entry = ItemEntry(
            section="item",
            fields=(ItemField("kind", "i_food", 2),),
        )
        calls = []
        card = ItemCardView(
            get_entry=lambda: entry,
            get_image=lambda section: None,
            can_edit=lambda: True,
            on_field_delete=lambda section, key: (
                calls.append((section, key)) or True
            ),
        )
        card.refresh()
        card._delete_selected_line(entry, entry.fields[0])
        self.assertEqual(calls, [("item", "kind")])


class ItemViewerWindowSmokeTest(unittest.TestCase):
    def test_window_creates_card_preview(self):
        window = ItemViewerWindow(
            can_edit=lambda: True,
            on_item_entry=lambda section: None,
        )
        self.assertIsNotNone(window.card)
        self.assertTrue(window.card._preview)

    def test_context_menu_opens_item_tab(self):
        opened = []
        window = ItemViewerWindow(
            can_edit=lambda: True,
            on_item_entry=lambda section: None,
            on_open_card=opened.append,
        )
        item = ItemEntry(
            section="item",
            fields=(ItemField("kind", "i_food", 2),),
        )
        window.set_catalog(
            ItemCatalog(items=(item,), source_path=Path("system.ltx")),
            {},
        )
        window.resize(800, 500)
        window.show()
        _app.processEvents()

        index = window.proxy.index(0, 0)
        rect = window.list_view.visualRect(index)
        if rect.isValid() and not rect.isEmpty():
            position = window.list_view.viewport().mapTo(
                window.list_view,
                rect.center(),
            )
        else:
            position = QPoint(20, 20)

        def fake_exec(menu, *args, **kwargs):
            for action in menu.actions():
                if action.text() == "Открыть в новой вкладке":
                    return action
            return None

        with patch.object(QMenu, "exec_", fake_exec):
            window._on_item_context_menu(position)

        self.assertEqual(opened, ["item"])
        window.close()

    def test_context_menu_without_callback_does_not_show(self):
        window = ItemViewerWindow(can_edit=lambda: True)
        with patch.object(QMenu, "exec_") as exec_mock:
            window._on_item_context_menu(QPoint(10, 10))
        exec_mock.assert_not_called()
        window.close()


if __name__ == "__main__":
    unittest.main()
