# -*- coding: utf-8 -*-
"""Пересборка открытых resolved-вкладок после изменения зависимого файла."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from app.documents import ReplaceTextIntent
from sdk.features.projects import SavedDraft
from ui.bus import EventBus
from ui.editor import ResolvedView, _CHANGE_MARKER
from ui.editor_tabs import EditorTabs
from ui.platform_api import PlatformApi

_ALIVE = []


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


class _Forest:
    def __init__(self, roots, include_parents=None, node_parent=None):
        self.roots = [Path(path) for path in roots]
        self.roots_set = set(self.roots)
        self.files = list(self.roots)
        self.xml_files = []
        self.include_parents = {
            Path(child): [Path(parent) for parent in parents]
            for child, parents in (include_parents or {}).items()
        }
        self.node_parent = {
            Path(child): Path(parent)
            for child, parent in (node_parent or {}).items()
        }
        self.scan_dir = ""


class _Resolve:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def assemble_resolved(
        self,
        path,
        forest,
        config_dir,
        log=None,
        overlay=None,
        include_sections=False,
    ):
        self.calls.append(path)
        lines = self.text.count("\n") + 1
        return SimpleNamespace(
            text=self.text,
            line_sources=(None,) * lines,
            sections=(),
        )

    def resolve_xml(self, *_args, **_kwargs):
        raise AssertionError("XML не ожидался")


class _Services:
    def __init__(self, text):
        self.tree = self
        self.cache_control = self
        self.resolve = _Resolve(text)
        self.invalidated_roots = []

    def invalidate_paths(self, roots):
        self.invalidated_roots.append(set(roots))

    def invalidate_resolver_cache(self):
        pass


class _DeferredTasks:
    """Задачи ждут явного выполнения, чтобы проверить промежуточный UI."""

    def __init__(self):
        self.jobs = []

    def run(
        self,
        fn,
        on_done=None,
        on_log=None,
        owner=None,
        operation_key=None,
        title=None,
        depends_on=(),
        priority=0,
    ):
        self.jobs.append(
            {
                "fn": fn,
                "on_done": on_done,
                "operation_key": operation_key,
                "title": title,
                "owner": owner,
            }
        )
        return None

    def cancel_owner(self, _owner):
        return 0

    def finish_all(self):
        while self.jobs:
            job = self.jobs.pop(0)
            result = job["fn"](lambda _message: None)
            if job["on_done"] is not None:
                job["on_done"](result, None)


class ResolvedDependencyRefreshTest(unittest.TestCase):
    def setUp(self):
        self.app = qapp()

    def _api(self, root, text):
        self.events = EventBus()
        self.services = _Services(text)
        self.tasks = _DeferredTasks()
        api = PlatformApi(
            self.events,
            SimpleNamespace(register=lambda *a, **k: None),
            self.tasks,
            self.services,
            SimpleNamespace(
                projects_dir=Path(root) / "projects",
                app_dir=Path(root),
            ),
        )
        window = _Window(self.events)
        api.window = window
        api.project.create("dependency", save_mode="root")
        _ALIVE.append((api, window))
        return api, window

    def _open_parent(self, api, window, root, text):
        tab_id = "base.resolved:game.ltx"
        self.assertTrue(
            api.open_resolved_tab(
                tab_id,
                "[Res]game.ltx",
                text,
                (None,) * (text.count("\n") + 1),
                root,
            )
        )
        view = window.editor.get_tab(tab_id)
        self.assertIsInstance(view, ResolvedView)
        self.addCleanup(view._lexer_scheduler.stop)
        view.set_editable(True)
        return tab_id, view

    def test_saved_child_rebuilds_parent_with_clock_readonly_and_marker(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "configs" / "game.ltx"
            child = Path(d) / "configs" / "game_levels_music.ltx"
            text = (
                "[agroprom_musics]\n"
                "music\\level\\_shared\\music_01 = 0,24,0,40,20,40\n"
            )
            new_text = text.replace("20,40", "20,41")
            api, window = self._api(d, new_text)
            forest = _Forest(
                [root],
                include_parents={child: [root]},
                node_parent={child: root},
            )
            api.workspace.set_forest(forest)
            tab_id, view = self._open_parent(api, window, root, text)

            api._invalidate_saved(
                [
                    SavedDraft(
                        kind="resolved",
                        key="child.resolved",
                        path=child,
                        revision=1,
                    )
                ]
            )

            self.assertEqual(len(self.tasks.jobs), 1)
            self.assertEqual(self.services.invalidated_roots, [{root}])
            self.assertTrue(window.editor.is_tab_invalidated(tab_id))
            self.assertTrue(window.editor.is_tab_busy(tab_id))
            self.assertTrue(view.editor.isReadOnly())
            self.assertEqual(
                window.editor.tabText(window.editor.indexOf(view)),
                "[read-only] [Res]game.ltx",
            )
            self.assertIn("20,40", view.text())

            self.tasks.finish_all()

            self.assertFalse(window.editor.is_tab_invalidated(tab_id))
            self.assertFalse(window.editor.is_tab_busy(tab_id))
            self.assertFalse(view.editor.isReadOnly())
            self.assertEqual(
                window.editor.tabText(window.editor.indexOf(view)),
                "[Res]game.ltx",
            )
            self.assertIn("20,41", view.text())
            self.assertTrue(
                view.editor.markersAtLine(1) & (1 << _CHANGE_MARKER)
            )

    def test_saved_file_rebuilds_same_root_resolved_tab(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "configs" / "game.ltx"
            text = (
                "[agroprom_musics]\n"
                "music\\level\\_shared\\music_01 = 0,24,0,40,20,40\n"
            )
            new_text = text.replace("20,40", "20,43")
            api, window = self._api(d, new_text)
            forest = _Forest([root])
            api.workspace.set_forest(forest)
            tab_id, view = self._open_parent(api, window, root, text)

            api._invalidate_saved(
                [
                    SavedDraft(
                        kind="file",
                        key=str(root),
                        path=root,
                        revision=1,
                    )
                ]
            )

            self.assertEqual(len(self.tasks.jobs), 1)
            self.assertTrue(window.editor.is_tab_invalidated(tab_id))
            self.assertTrue(view.editor.isReadOnly())
            self.assertEqual(
                window.editor.tabText(window.editor.indexOf(view)),
                "[read-only] [Res]game.ltx",
            )
            self.assertIn("20,40", view.text())

            self.tasks.finish_all()

            self.assertFalse(window.editor.is_tab_invalidated(tab_id))
            self.assertFalse(view.editor.isReadOnly())
            self.assertEqual(
                window.editor.tabText(window.editor.indexOf(view)),
                "[Res]game.ltx",
            )
            self.assertIn("20,43", view.text())
            self.assertTrue(
                view.editor.markersAtLine(1) & (1 << _CHANGE_MARKER)
            )

    def test_saved_resolved_draft_does_not_rebuild_same_root_tab(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "configs" / "game.ltx"
            text = "[agroprom_musics]\nkey = 1\n"
            api, window = self._api(d, "[agroprom_musics]\nkey = 2\n")
            api.workspace.set_forest(_Forest([root]))
            tab_id, view = self._open_parent(api, window, root, text)

            api._invalidate_saved(
                [
                    SavedDraft(
                        kind="resolved",
                        key="same.resolved",
                        path=root,
                        revision=1,
                    )
                ]
            )

            self.assertEqual(self.tasks.jobs, [])
            self.assertFalse(view.editor.isReadOnly())
            self.assertIn("key = 1", view.text())

    def test_saved_unrelated_file_does_not_rebuild_parent(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "configs" / "game.ltx"
            other = Path(d) / "configs" / "other.ltx"
            text = "[agroprom_musics]\nkey = 1\n"
            api, window = self._api(d, "[agroprom_musics]\nkey = 2\n")
            api.workspace.set_forest(
                _Forest([root, other], node_parent={})
            )
            tab_id, view = self._open_parent(api, window, root, text)

            api._invalidate_saved(
                [
                    SavedDraft(
                        kind="file",
                        key=str(other),
                        path=other,
                        revision=1,
                    )
                ]
            )

            self.assertEqual(self.tasks.jobs, [])
            self.assertFalse(window.editor.is_tab_invalidated(tab_id))
            self.assertFalse(window.editor.is_tab_busy(tab_id))
            self.assertFalse(view.editor.isReadOnly())
            self.assertIn("key = 1", view.text())

    def test_owner_projected_parent_refreshes_after_owner_file_save(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "configs" / "game.ltx"
            child = Path(d) / "configs" / "game_levels_music.ltx"
            text = (
                "[agroprom_musics]\n"
                "music\\level\\_shared\\music_01 = 0,24,0,40,20,40\n"
            )
            new_text = text.replace("20,40", "20,42")
            api, window = self._api(d, new_text)
            forest = _Forest(
                [root],
                include_parents={child: [root]},
                node_parent={child: root},
            )
            api.workspace.set_forest(forest)
            tab_id, view = self._open_parent(api, window, root, text)
            document = api.resolved_document(tab_id)
            self.assertTrue(
                document.apply(
                    ReplaceTextIntent(
                        new_text,
                        line_sources=(None,) * (new_text.count("\n") + 1),
                        persist=False,
                        owner_projected=True,
                    )
                )
            )
            self.assertTrue(document.is_dirty)
            self.assertTrue(document.owner_projected)

            api._invalidate_saved(
                [
                    SavedDraft(
                        kind="file",
                        key="child",
                        path=child,
                        revision=1,
                    )
                ]
            )

            self.assertFalse(document.is_dirty)
            self.assertEqual(len(self.tasks.jobs), 1)
            self.assertTrue(window.editor.is_tab_invalidated(tab_id))
            self.assertTrue(window.editor.is_tab_busy(tab_id))
            self.assertTrue(view.editor.isReadOnly())
            self.assertEqual(
                window.editor.tabText(window.editor.indexOf(view)),
                "[read-only] [Res]game.ltx",
            )

            self.tasks.finish_all()

            self.assertFalse(window.editor.is_tab_invalidated(tab_id))
            self.assertFalse(window.editor.is_tab_busy(tab_id))
            self.assertFalse(view.editor.isReadOnly())
            self.assertEqual(
                window.editor.tabText(window.editor.indexOf(view)),
                "[Res]game.ltx",
            )
            self.assertIn("20,42", view.text())
            self.assertTrue(
                view.editor.markersAtLine(1) & (1 << _CHANGE_MARKER)
            )

    def test_saved_child_does_not_overwrite_dirty_parent(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "configs" / "game.ltx"
            child = Path(d) / "configs" / "game_levels_music.ltx"
            text = "[agroprom_musics]\nkey = 1\n"
            api, window = self._api(d, "[agroprom_musics]\nkey = 2\n")
            api.workspace.set_forest(
                _Forest(
                    [root],
                    include_parents={child: [root]},
                    node_parent={child: root},
                )
            )
            tab_id, view = self._open_parent(api, window, root, text)
            document = api.resolved_document(tab_id)
            document.apply(
                ReplaceTextIntent(
                    "[agroprom_musics]\nkey = 9\n",
                    line_sources=(None, None, None),
                    persist=False,
                )
            )

            api._invalidate_saved(
                [
                    SavedDraft(
                        kind="resolved",
                        key="child.resolved",
                        path=child,
                        revision=1,
                    )
                ]
            )

            self.assertEqual(self.tasks.jobs, [])
            self.assertFalse(window.editor.is_tab_invalidated(tab_id))
            self.assertFalse(view.editor.isReadOnly())
            self.assertTrue(document.is_dirty)
            self.assertIn("key = 9", document.current_text)


class WorkspaceDependsOnTest(unittest.TestCase):
    def test_nested_include_dependency(self):
        root = Path("configs") / "game.ltx"
        mid = Path("configs") / "mid.ltx"
        leaf = Path("configs") / "leaf.ltx"
        other = Path("configs") / "other.ltx"
        forest = _Forest(
            [root, other],
            include_parents={mid: [root], leaf: [mid]},
            node_parent={mid: root, leaf: mid},
        )
        api = PlatformApi(
            EventBus(),
            SimpleNamespace(register=lambda *a, **k: None),
            None,
            None,
            SimpleNamespace(
                projects_dir=Path("projects"),
                app_dir=Path("."),
            ),
        )
        api.workspace.set_forest(forest)

        self.assertTrue(api.workspace.depends_on(root, [leaf]))
        self.assertTrue(api.workspace.depends_on(mid, [leaf]))
        self.assertFalse(api.workspace.depends_on(other, [leaf]))
        self.assertFalse(api.workspace.depends_on(root, [other]))


if __name__ == "__main__":
    unittest.main()
