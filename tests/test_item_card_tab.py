# -*- coding: utf-8 -*-
"""Карточка предмета как вкладка основного окна."""

import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401
from tests.item_domain_support import make_viewer_feature

from tests.qt_support import qapp
from sdk.contracts.events import Events
from sdk.features.documents import (
    ResolvedSection,
    ResolvedSectionValue,
    make_tab_id,
)
from sdk.features.items import ItemEntry, ItemField
from ui.bus import EventBus
from app.documents import (
    BatchFieldEditIntent,
    ResolvedDocumentSession,
    prepare_impact_batch_target,
    prepared_field_batch_from_target,
)
from ui.editor_tabs import EditorTabs
from modules.item_browser.item_viewer import ItemCardView, ItemViewerFeature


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


def _apply_impact_field(document, section, key, value):
    target = prepare_impact_batch_target(
        document.current_text,
        document.provenance_sections(),
        ((section, key, "set", value),),
    )
    prepared = prepared_field_batch_from_target(
        target,
        document.current_text,
        document.line_sources,
    )
    return document.apply(BatchFieldEditIntent(prepared))

_app = qapp()


class _Ui:
    def __init__(self, tabs, events):
        self.tabs = tabs
        self.events = events
        self.errors = []

    def open_tab(self, spec, widget):
        self.tabs.open_tab(spec.id, spec.title, widget)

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
        return self.events.subscribe(action, handler, priority=priority)


class _Documents:
    def __init__(self, document):
        self.document = document

    def retain_resolved_document(self, tab_id):
        if tab_id != self.document.tab_id:
            return False
        self.document.retain()
        return True

    def release_resolved_document(self, tab_id):
        if tab_id != self.document.tab_id:
            return False
        self.document.release()
        return True

    def resolved_draft(self, tab_id):
        if tab_id != self.document.tab_id:
            return None
        return self.document.snapshot()

    def has_resolved_document(self, tab_id):
        return tab_id == self.document.tab_id

    def resolved_document_title(self, tab_id):
        return self.document.title

    def apply_resolved_field_edit(self, tab_id, section, key, value):
        if tab_id != self.document.tab_id:
            return False
        return _apply_impact_field(self.document, section, key, value)

    def apply_resolved_line_edit(self, tab_id, action, line_number, text=""):
        if tab_id != self.document.tab_id:
            return False
        return self.document.apply_line_edit(action, line_number, text)

    def apply_resolved_line_edit_async(
        self,
        tab_id,
        action,
        line_number,
        text="",
        section="",
        on_done=None,
    ):
        ok = self.apply_resolved_line_edit(
            tab_id,
            action,
            line_number,
            text,
        )
        if on_done is not None:
            on_done(ok, None if ok else "edit failed")
        return True

    def undo_resolved_document(self, tab_id):
        return self.document.undo()

    def redo_resolved_document(self, tab_id):
        return self.document.redo()

    def open_resolved_document(self, tab_id, line_number=None):
        return True


class _Items:
    def __init__(self, documents):
        self._documents = documents

    def item_entry(self, tab_id, section):
        document = self._documents.document
        if tab_id != document.tab_id:
            return None
        text = document.current_text
        if "[%s]" % section not in text:
            return None
        value = "i_med" if "kind = i_med" in text else "i_food"
        return ItemEntry(
            section=section,
            fields=(ItemField("kind", value, 2),),
        )

    def build_item_entry(self, forest, text, section, log=None, overlay=None):
        return self.item_entry(self._documents.document.tab_id, section)

    def build_item_entry_from_block(
        self,
        forest,
        block_text,
        section,
        offset=0,
        log=None,
        overlay=None,
    ):
        return self.item_entry(self._documents.document.tab_id, section)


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
    def __init__(self, events, ui, documents, items):
        self.events = events
        self.ui = ui
        self.services = None
        self.documents = documents
        self.items = items
        self.projects = ui
        self.tasks = _Tasks()
        self.paths = SimpleNamespace(
            key=lambda value: str(Path(value)).lower(),
        )


class ItemCardTabTest(unittest.TestCase):
    def setUp(self):
        self.bus = EventBus()
        self.tabs = EditorTabs(events=self.bus)
        self.document = ResolvedDocumentSession(
            "base.resolved:system.ltx",
            "system.ltx",
            "[Res]system.ltx",
            "[item]\nkind = i_food\ncost = 10\n",
            line_sources=(None, None, None),
            events=self.bus,
            sections=_item_sections(),
        )
        self.ui = _Ui(self.tabs, self.bus)
        self.documents = _Documents(self.document)
        self.feature = make_viewer_feature(
            _Ctx(
                self.bus,
                self.ui,
                self.documents,
                _Items(self.documents),
            ),
            session=None,
        )
        self.feature._tab_id = self.document.tab_id
        self.feature._root_path = self.document.root_path
        self.feature._title = self.document.title

    def tearDown(self):
        self.feature.close()
        self.tabs.close()

    def test_open_card_creates_tab_and_retains_document(self):
        self.feature.open_card(self.document.tab_id, "item")

        card_tab = make_tab_id(
            "item",
            "item",
            parent=self.document.tab_id,
        )
        self.assertTrue(self.tabs.has_tab(card_tab))
        self.assertEqual(self.tabs.tabText(self.tabs.indexOf(
            self.tabs.get_tab(card_tab)
        )), "[item]item")
        self.assertIsInstance(self.tabs.get_tab(card_tab), ItemCardView)
        self.assertEqual(self.document.client_count, 1)
        self.assertEqual(
            self.tabs.get_tab(card_tab).source_label.text(),
            "Документ: system.ltx",
        )

    def test_tab_request_restores_item_card(self):
        requested = make_tab_id(
            "item",
            "item",
            parent=self.document.tab_id,
        )

        self.assertTrue(self.bus.dispatch(Events.UI_TAB_REQUESTED, requested))
        self.assertTrue(self.tabs.has_tab(requested))
        self.assertIsInstance(self.tabs.get_tab(requested), ItemCardView)
        self.assertEqual(self.document.client_count, 1)
        self.assertFalse(
            self.bus.dispatch(Events.UI_TAB_REQUESTED, "ogg_editor.abc")
        )

    def test_card_refreshes_after_document_change(self):
        self.feature.open_card(self.document.tab_id, "item")
        card_tab = make_tab_id(
            "item",
            "item",
            parent=self.document.tab_id,
        )
        card = self.tabs.get_tab(card_tab)
        card.refresh()
        self.assertEqual(card.fields_table.item(0, 1).text(), "i_food")

        self.assertTrue(
            _apply_impact_field(self.document, "item", "kind", "i_med")
        )
        self.feature._flush_refresh()

        self.assertEqual(card.fields_table.item(0, 1).text(), "i_med")
        self.assertEqual(self.ui.errors, [])

    def test_close_card_releases_document(self):
        self.feature.open_card(self.document.tab_id, "item")
        card_tab = make_tab_id(
            "item",
            "item",
            parent=self.document.tab_id,
        )
        self.tabs.close_tab(card_tab)
        self.assertEqual(self.document.client_count, 0)
        self.assertFalse(self.tabs.has_tab(card_tab))

    def test_open_same_card_twice_focuses_existing(self):
        self.feature.open_card(self.document.tab_id, "item")
        self.feature.open_card(self.document.tab_id, "item")
        card_tab = make_tab_id(
            "item",
            "item",
            parent=self.document.tab_id,
        )
        self.assertEqual(self.tabs.current_tab_id, card_tab)
        self.assertEqual(self.document.client_count, 1)

    def test_tab_undo_routes_to_document(self):
        self.feature.open_card(self.document.tab_id, "item")
        self.assertTrue(
            _apply_impact_field(self.document, "item", "kind", "i_med")
        )
        self.assertIn("kind = i_med", self.document.current_text)
        self.tabs.undo()
        self.assertIn("kind = i_food", self.document.current_text)


if __name__ == "__main__":
    unittest.main()
