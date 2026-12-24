# -*- coding: utf-8 -*-
"""Сквозной сценарий: resolved-вкладка + карточка предмета."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401
from tests.item_domain_support import make_viewer_feature

from sdk.features.documents import make_tab_id
from sdk.features.documents import ResolvedSection, ResolvedSectionValue

from tests.qt_support import qapp
from sdk.features.items import ItemEntry, ItemField
from ui.bus import EventBus
from ui.editor import ResolvedView
from ui.editor_tabs import EditorTabs
from ui.platform_api import PlatformApi
from modules.item_browser.item_viewer import ItemCardView, ItemViewerFeature

_app = qapp()


class _StatusBar:
    def showMessage(self, *_args, **_kwargs):
        pass


class _Window:
    def __init__(self):
        self.editor = EditorTabs(events=EventBus())
        self.logs = []

    def log(self, message):
        self.logs.append(str(message))

    def log_status(self, *_args, **_kwargs):
        pass

    def statusBar(self):
        return _StatusBar()

    def setWindowTitle(self, _title):
        pass

    def set_project_status(self, _status):
        pass

    def _update_project_menu(self):
        pass


class _Services:
    def __init__(self):
        self.cache_control = self
        self.tree = self
        self.resolve = self

    def invalidate_resolver_cache(self):
        return None

    def invalidate_paths(self, _paths):
        return None

    def build_item_entry_from_block(self, forest, block_text, section,
                                    offset=0, log=None, overlay=None):
        return self.build_item_entry(
            forest,
            block_text,
            section,
            log=log,
            overlay=overlay,
        )

    def build_item_entry(self, forest, resolved_text, section, log=None,
                         overlay=None):
        if not section or "[%s]" % section not in resolved_text:
            return None
        value = "i_med" if "kind = i_med" in resolved_text else "i_food"
        return ItemEntry(
            section=section,
            fields=(ItemField("kind", value, 2),),
        )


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
    def __init__(self, events, ui, tasks=None):
        self.events = events
        self.ui = ui
        self.services = _Services()
        self.documents = ui
        self.items = _Services()
        self.projects = ui
        self.tasks = tasks or _Tasks()
        self.paths = ui.paths


class ResolvedItemFlowTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.events = EventBus()
        self.commands = SimpleNamespace(register=lambda *a, **k: None)
        self.tasks = _Tasks()
        paths = SimpleNamespace(
            projects_dir=root / "projects",
            app_dir=root,
        )
        self.api = PlatformApi(
            self.events,
            self.commands,
            self.tasks,
            _Services(),
            paths,
        )
        self.window = _Window()
        self.window.editor = EditorTabs(events=self.events)
        self.api.window = self.window
        self.api.project.create("flow", save_mode="root")
        self.api.workspace.set_forest(object())

        self.tab_id = "base.resolved:system.ltx"
        self.owner_path = root / "system.ltx"
        self.owner_path.write_bytes(
            "[item]\nkind = i_food\ncost = 10\n"
            .replace("\n", "\r\n")
            .encode("cp1251")
        )
        owner_source = SimpleNamespace(path=self.owner_path)
        self.api.open_resolved_tab(
            self.tab_id,
            "[Res]system.ltx",
            "[item]\nkind = i_food\ncost = 10\n",
            (owner_source, owner_source, owner_source),
            root / "system.ltx",
            sections=(
                ResolvedSection(
                    "item",
                    (),
                    (
                        ResolvedSectionValue(
                            "kind", "i_food", "item", "", ("item",)
                        ),
                        ResolvedSectionValue(
                            "cost", "10", "item", "", ("item",)
                        ),
                    ),
                ),
            ),
        )
        self.view = self.window.editor.get_tab(self.tab_id)
        self.document = self.api.resolved_document(self.tab_id)

        self.feature = make_viewer_feature(
            _Ctx(self.events, self.api, self.tasks),
            session=None,
        )
        self.feature._tab_id = self.tab_id
        self.feature._root_path = root / "system.ltx"
        self.feature._title = "[Res]system.ltx"

    def tearDown(self):
        self.feature.close()
        self.window.editor.close()

    def test_open_resolved_tab_binds_document(self):
        self.assertIsInstance(self.view, ResolvedView)
        self.assertIs(self.view.document, self.document)
        self.assertEqual(
            self.window.editor.tabText(
                self.window.editor.indexOf(self.view)
            ),
            "[Res]system.ltx",
        )

    def test_edit_updates_document_and_view(self):
        self.assertTrue(
            self.api.apply_resolved_field_edit(
                self.tab_id,
                "item",
                "kind",
                "i_med",
            )
        )
        self.assertIn("kind = i_med", self.document.current_text)
        self.assertIn("kind = i_med", self.view.text())

    def test_card_tab_reflects_document_edits(self):
        self.feature.open_card(self.tab_id, "item")
        card_tab = make_tab_id("item", "item", parent=self.tab_id)
        card = self.window.editor.get_tab(card_tab)
        self.assertIsInstance(card, ItemCardView)
        card.refresh()
        self.assertEqual(card.fields_table.item(0, 1).text(), "i_food")

        self.api.apply_resolved_field_edit(
            self.tab_id,
            "item",
            "kind",
            "i_med",
        )
        self.feature._flush_refresh()

        self.assertEqual(card.fields_table.item(0, 1).text(), "i_med")
        self.assertIn("kind = i_med", self.view.text())

    def test_typing_uses_focus_line_to_refresh_card(self):
        self.feature.open_card(self.tab_id, "item")
        card_tab = make_tab_id("item", "item", parent=self.tab_id)
        card = self.window.editor.get_tab(card_tab)
        card.refresh()
        self.assertEqual(card.fields_table.item(0, 1).text(), "i_food")

        self.document.replace_text(
            "[item]\nkind = i_med\n",
            focus_line=1,
        )
        self.feature._flush_refresh()

        self.assertEqual(card.fields_table.item(0, 1).text(), "i_med")

    def test_card_edit_updates_resolved_view(self):
        self.feature.open_card(self.tab_id, "item")
        card_tab = make_tab_id("item", "item", parent=self.tab_id)
        card = self.window.editor.get_tab(card_tab)
        card.refresh()

        card.fields_table.item(0, 1).setText("i_med")
        self.assertIn("kind = i_med", self.document.current_text)
        self.assertIn("kind = i_med", self.view.text())

    def test_item_under_cursor_opens_card(self):
        self.api.register_editor_section_action(
            "Открыть карточку предмета",
            lambda context: (
                self.feature.open_card(context.tab_id, context.section)
                or True
            ),
            shortcut="Ctrl+Shift+I",
            predicate=lambda context: context.document_format != "xml",
        )
        self.view.editor.setCursorPosition(0, 0)
        self.assertTrue(
            self.api.run_editor_section_action(
                "Открыть карточку предмета"
            )
        )

        card_tab = make_tab_id("item", "item", parent=self.tab_id)
        self.assertTrue(self.window.editor.has_tab(card_tab))
        self.assertEqual(
            self.window.editor.tabText(
                self.window.editor.indexOf(
                    self.window.editor.get_tab(card_tab)
                )
            ),
            "[item]item",
        )

    def test_reopen_clean_document_refreshes_text(self):
        self.api.open_resolved_tab(
            self.tab_id,
            "[Res]system.ltx",
            "[item]\nkind = i_new\n",
            (None, None, None),
            self.owner_path,
        )
        self.assertEqual(
            self.document.current_text,
            "[item]\nkind = i_new\n",
        )
        self.assertIn("kind = i_new", self.view.text())
        self.assertFalse(self.document.is_dirty)

    def test_reopen_dirty_document_keeps_draft(self):
        self.api.apply_resolved_field_edit(
            self.tab_id,
            "item",
            "kind",
            "i_med",
        )
        self.assertTrue(self.document.is_dirty)
        self.api.open_resolved_tab(
            self.tab_id,
            "[Res]system.ltx",
            "[item]\nkind = i_external\n",
            (None, None, None),
            self.owner_path,
        )
        self.assertIn("kind = i_med", self.document.current_text)

    def test_saved_changes_are_not_overwritten_by_reopen(self):
        self.api.apply_resolved_field_edit(
            self.tab_id,
            "item",
            "kind",
            "i_med",
        )
        self.api.save_project_now()
        self.assertFalse(self.document.is_dirty)
        self.assertTrue(self.document.has_changes)

        self.api.open_resolved_tab(
            self.tab_id,
            "[Res]system.ltx",
            "[item]\nkind = i_external\n",
            (None, None, None),
            self.owner_path,
        )
        self.assertIn("kind = i_med", self.document.current_text)

    def test_closing_resolved_tab_keeps_document_for_open_card(self):
        self.feature.open_card(self.tab_id, "item")
        self.window.editor.close_tab(self.tab_id)
        self.assertIsNotNone(self.api.resolved_document(self.tab_id))

        card_tab = make_tab_id("item", "item", parent=self.tab_id)
        self.window.editor.close_tab(card_tab)
        self.assertIsNone(self.api.resolved_document(self.tab_id))


if __name__ == "__main__":
    unittest.main()
