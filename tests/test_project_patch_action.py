# -*- coding: utf-8 -*-
"""Окно: меню «Проект» и строка состояния."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from PyQt5.QtWidgets import QLabel

from tests.qt_support import qapp
from ui.bus import EventBus
from ui.main_window import MainWindow
from ui.platform_api import PlatformApi


class ProjectPatchActionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qapp()

    def _window(self, root):
        api = PlatformApi(
            EventBus(),
            SimpleNamespace(register=lambda *a, **k: None),
            None,
            SimpleNamespace(
                tree=SimpleNamespace(
                    tree_query=SimpleNamespace(
                        sort_nodes=lambda nodes: nodes,
                    ),
                ),
            ),
            SimpleNamespace(
                projects_dir=Path(root) / "projects",
                app_dir=Path(root),
            ),
        )
        window = MainWindow(api)
        self.addCleanup(window.close)
        return window

    @staticmethod
    def _project_state(api, active, changes, dirty, saving, pending):
        api.is_project_active = lambda: active
        api.project_has_changes = lambda: changes
        api.project_has_dirty = lambda: dirty
        api.project_is_saving = lambda: saving
        api.project_has_pending_edits = lambda: pending

    def _patch_enabled(self, window, **state):
        self._project_state(window.api, **state)
        window._update_project_menu()
        return window.project_patch_action.isEnabled()

    def test_action_is_enabled_despite_unsaved_changes(self):
        with tempfile.TemporaryDirectory() as d:
            window = self._window(d)

            self.assertTrue(
                self._patch_enabled(
                    window,
                    active=True,
                    changes=True,
                    dirty=True,
                    saving=False,
                    pending=False,
                )
            )

    def test_action_is_enabled_while_save_or_edit_is_running(self):
        with tempfile.TemporaryDirectory() as d:
            window = self._window(d)

            self.assertTrue(
                self._patch_enabled(
                    window,
                    active=True,
                    changes=True,
                    dirty=False,
                    saving=True,
                    pending=True,
                )
            )

    def test_action_is_disabled_without_project_or_changes(self):
        with tempfile.TemporaryDirectory() as d:
            window = self._window(d)

            self.assertFalse(
                self._patch_enabled(
                    window,
                    active=False,
                    changes=True,
                    dirty=False,
                    saving=False,
                    pending=False,
                )
            )
            self.assertFalse(
                self._patch_enabled(
                    window,
                    active=True,
                    changes=False,
                    dirty=False,
                    saving=False,
                    pending=False,
                )
            )


    def test_statusbar_does_not_show_patch_write_banner(self):
        with tempfile.TemporaryDirectory() as d:
            window = self._window(d)
            texts = [
                label.text()
                for label in window.statusBar().findChildren(QLabel)
            ]
            self.assertFalse(
                [text for text in texts if "Запись патчей" in text]
            )


if __name__ == "__main__":
    unittest.main()
