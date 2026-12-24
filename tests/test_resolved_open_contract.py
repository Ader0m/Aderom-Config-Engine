# -*- coding: utf-8 -*-
"""Контракт открытия resolved-документов (P0-02)."""

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from PyQt5.QtCore import QEventLoop, QTimer
from sdk.contracts.events import Events
from sdk.features.documents import DocumentApi, make_tab_id
from ui.bus import EventBus
from ui.editor_tabs import EditorTabs
from ui.platform.sdk_bridge import DocumentApiAdapter
from ui.platform.tasks import TaskService
from ui.platform_api import PlatformApi

_app = qapp()


class _StatusBar:
    def showMessage(self, *_args, **_kwargs):
        pass


class _Window:
    def __init__(self, events):
        self.editor = EditorTabs(events=events)
        self.logs = []
        self.project_status = ""

    def log(self, message):
        self.logs.append(str(message))

    def log_status(self, *_args, **_kwargs):
        pass

    def statusBar(self):
        return _StatusBar()

    def setWindowTitle(self, *_args):
        pass

    def set_project_status(self, text):
        self.project_status = str(text)

    def _update_project_menu(self):
        pass


class _Services:
    def __init__(self):
        self.cache_control = self
        self.tree = self
        self.resolve = self

    def invalidate_resolver_cache(self):
        return None


class _InlineTasks:
    def run(self, fn, on_done=None, on_log=None, **kwargs):
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return None


class ResolvedOpenContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.events = EventBus()
        self.commands = SimpleNamespace(register=lambda *a, **k: None)
        paths = SimpleNamespace(
            projects_dir=self.root / "projects",
            app_dir=self.root,
        )
        self.api = PlatformApi(
            self.events,
            self.commands,
            _InlineTasks(),
            _Services(),
            paths,
        )
        self.window = _Window(self.events)
        self.api.window = self.window
        self.api.project.create("open_contract", save_mode="root")
        self.api.workspace.set_forest(object())

    def tearDown(self):
        self.window.editor.close()

    def test_slow_view_log_includes_resolve_elapsed(self):
        self.api._log_slow_view(
            "resolved",
            "[Res]system.ltx",
            0.32,
            0.47,
            1.40,
        )

        self.assertEqual(
            self.window.logs[-1],
            "[resolved] отрисовка 1.87 s (контент 0.47, вкладка 1.40), "
            "резолв 0.32 s: [Res]system.ltx",
        )

    def test_open_resolved_tab_reports_resolve_task_elapsed(self):
        service = TaskService()
        self.addCleanup(service.shutdown, 1000)
        self.api.tasks = service
        calls = []
        self.api._log_slow_view = lambda *args: calls.append(args)
        result = []

        def work(_log):
            time.sleep(0.05)
            return "[sec]\nx = 1\n", (None, None, None)

        def done(payload, error):
            if error is not None:
                result.append(error)
                return
            text, line_sources = payload
            result.append(
                self.api.open_resolved_tab(
                    "base.resolved:slow.ltx",
                    "[Res]slow.ltx",
                    text,
                    line_sources,
                    self.root / "slow.ltx",
                )
            )

        service.run(work, on_done=done)
        loop = QEventLoop()
        timer = QTimer()
        timer.setInterval(10)
        timer.timeout.connect(lambda: result and loop.quit())
        timer.start()
        QTimer.singleShot(3000, loop.quit)
        loop.exec_()
        timer.stop()

        self.assertEqual(result, [True])
        self.assertEqual(len(calls), 1)
        kind, title, resolve_elapsed, _content, _tab = calls[0]
        self.assertEqual(kind, "resolved")
        self.assertEqual(title, "[Res]slow.ltx")
        self.assertGreaterEqual(resolve_elapsed, 0.04)

    def test_xml_draft_restores_with_xml_document_format(self):
        tab_id = "base.resolved_xml:items.xml"
        root_path = self.root / "items.xml"
        text = "<root>\n<a/>\n</root>\n"
        self.api.project.update_resolved_draft(
            tab_id,
            root_path,
            "RESOLVED XML: items.xml",
            text,
            text,
            (None, None, None, None),
        )

        self.assertTrue(self.api.open_resolved_document(tab_id))

        document = self.api.resolved_document(tab_id)
        self.assertIsNotNone(document)
        self.assertEqual(document.document_format, "xml")
        self.assertTrue(document.is_xml)
        view = self.window.editor.get_tab(tab_id)
        self.assertIsNotNone(view)
        self.assertIs(view.document, document)
        self.assertFalse(view._source_visible)

    def test_ltx_draft_restores_with_ltx_document_format(self):
        tab_id = "base.resolved:system.ltx"
        root_path = self.root / "system.ltx"
        text = "[sec]\nx = 1\n"
        self.api.project.update_resolved_draft(
            tab_id,
            root_path,
            "[Res]system.ltx",
            text,
            text,
            (None, None, None),
        )

        self.assertTrue(self.api.open_resolved_document(tab_id))

        document = self.api.resolved_document(tab_id)
        self.assertIsNotNone(document)
        self.assertEqual(document.document_format, "ltx")
        self.assertFalse(document.is_xml)
        view = self.window.editor.get_tab(tab_id)
        self.assertIsNotNone(view)
        self.assertIs(view.document, document)
        self.assertTrue(view._source_visible)

    def test_resolved_open_does_not_borrow_foreign_active_request_id(self):
        foreign_path = self.root / "foreign.ltx"
        own_path = self.root / "own.ltx"
        foreign_id = self.api._queue_file_action(foreign_path, "line", 10)
        opened = []
        self.events.subscribe(Events.FILE_OPENED, opened.append)

        result = self.api._run_file_request(
            foreign_id,
            lambda: self.api.open_resolved_tab(
                "base.resolved:own.ltx",
                "[Res]own.ltx",
                "[sec]\nx = 1\n",
                (None, None, None),
                own_path,
            ),
        )

        self.assertTrue(result)
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0].tab_id, "base.resolved:own.ltx")
        self.assertEqual(opened[0].request_id, 0)
        self.assertIn(foreign_id, self.api._pending_file_actions)

    def test_resolved_open_does_not_claim_pending_request_id(self):
        path = self.root / "pending.ltx"
        pending_id = self.api._queue_file_action(path, "line", 10)
        opened = []
        self.events.subscribe(Events.FILE_OPENED, opened.append)

        self.assertTrue(
            self.api.open_resolved_tab(
                "base.resolved:pending.ltx",
                "[Res]pending.ltx",
                "[sec]\nx = 1\n",
                (None, None, None),
                path,
            )
        )

        self.assertEqual(len(opened), 1)
        self.assertNotEqual(opened[0].request_id, pending_id)
        self.assertEqual(opened[0].request_id, 0)

    def test_resolved_open_keeps_explicit_request_id(self):
        path = self.root / "explicit.ltx"
        opened = []
        self.events.subscribe(Events.FILE_OPENED, opened.append)

        self.assertTrue(
            self.api.open_resolved_tab(
                "base.resolved:explicit.ltx",
                "[Res]explicit.ltx",
                "[sec]\nx = 1\n",
                (None, None, None),
                path,
                request_id=41,
            )
        )

        self.assertEqual(opened[0].request_id, 41)

    def test_existing_xml_branch_preserves_sources_visible(self):
        tab_id = "base.resolved_xml:items.xml"
        path = self.root / "items.xml"
        sources = (None, None, None, None)

        self.assertTrue(
            self.api.open_resolved_tab(
                tab_id,
                "RESOLVED XML: items.xml",
                "<root>\n<a/>\n</root>\n",
                sources,
                path,
                document_format="xml",
            )
        )
        view = self.window.editor.get_tab(tab_id)
        self.assertIsNotNone(view)
        self.assertFalse(view._source_visible)

        self.assertTrue(
            self.api.open_resolved_tab(
                tab_id,
                "RESOLVED XML: items.xml",
                "<root>\n<b/>\n</root>\n",
                sources,
                path,
                document_format="xml",
            )
        )

        self.assertIs(self.window.editor.get_tab(tab_id), view)
        self.assertFalse(view._source_visible)
        self.assertIn("<b/>", view.text())

    def test_open_resolved_document_returns_false_when_open_tab_rejected(self):
        tab_id = "ui.editor"
        root_path = self.root / "reserved.ltx"
        text = "[sec]\nx = 1\n"
        self.api.project.update_resolved_draft(
            tab_id,
            root_path,
            "[Res]reserved.ltx",
            text,
            text,
            (None, None, None),
        )

        self.assertFalse(self.api.open_resolved_document(tab_id))

    def test_open_resolved_document_returns_false_without_window(self):
        tab_id = "base.resolved:nowindow.ltx"
        root_path = self.root / "nowindow.ltx"
        text = "[sec]\nx = 1\n"
        self.api.project.update_resolved_draft(
            tab_id,
            root_path,
            "[Res]nowindow.ltx",
            text,
            text,
            (None, None, None),
        )
        self.api.window = None

        self.assertFalse(self.api.open_resolved_document(tab_id))
        self.assertIsNotNone(self.api.resolved_document(tab_id))

    def test_single_open_resolved_tab_supports_ltx_and_xml(self):
        ltx_id = make_tab_id("resolved", "system.ltx")
        xml_id = make_tab_id("resolved", "items.xml", document_format="xml")
        self.assertEqual(ltx_id, "base.resolved:system.ltx")
        self.assertEqual(xml_id, "base.resolved_xml:items.xml")

        self.assertTrue(
            self.api.open_resolved_tab(
                ltx_id,
                "[Res]system.ltx",
                "[sec]\nx = 1\n",
                (None, None, None),
                self.root / "system.ltx",
            )
        )
        self.assertEqual(
            self.api.resolved_document(ltx_id).document_format,
            "ltx",
        )
        self.assertTrue(
            self.api.open_resolved_tab(
                xml_id,
                "RESOLVED XML: items.xml",
                "<root>\n<a/>\n</root>\n",
                (None, None, None, None),
                self.root / "items.xml",
                document_format="xml",
            )
        )
        document = self.api.resolved_document(xml_id)
        self.assertEqual(document.document_format, "xml")
        self.assertTrue(document.is_xml)
        view = self.window.editor.get_tab(xml_id)
        self.assertIsNotNone(view)
        self.assertFalse(view._source_visible)

    def test_old_resolved_open_duplicates_are_removed(self):
        for name in ("open_xml_resolved_tab", "ensure_resolved_document"):
            self.assertFalse(hasattr(DocumentApi, name), name)
            self.assertFalse(hasattr(DocumentApiAdapter, name), name)
            self.assertFalse(hasattr(PlatformApi, name), name)
        self.assertFalse(hasattr(DocumentApi, "DocumentViewerApi"))
        import sdk.features.documents as documents
        self.assertFalse(hasattr(documents, "DocumentViewerApi"))

    def test_make_tab_id_common_factory(self):
        self.assertEqual(
            make_tab_id("resolved", "system.ltx"),
            "base.resolved:system.ltx",
        )
        self.assertEqual(
            make_tab_id("resolved", "items.xml", document_format="xml"),
            "base.resolved_xml:items.xml",
        )
        self.assertEqual(
            make_tab_id("resolved", "items.xml"),
            "base.resolved_xml:items.xml",
        )
        self.assertEqual(
            make_tab_id("raw", "mod_items.ltx"),
            "base.raw:mod_items.ltx",
        )
        self.assertEqual(
            make_tab_id("item", "Section", parent="base.resolved:system.ltx"),
            "base.resolved:system.ltx#item:section",
        )
        self.assertEqual(
            make_tab_id("my_module.window", "key"),
            "my_module.window:key",
        )


if __name__ == "__main__":
    unittest.main()
